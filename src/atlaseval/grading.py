"""Independent verification. A completed agent process is not a passing score."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from . import atlasbench, tasks
from .adapters.process import invoke
from .domain import Agent, Execution, Grade, Receipt, Task, Verdict
from .ports import InfrastructureError, InvalidSubmission, Verifier
from .storage import sha, snapshot

IMAGE = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"

# No shared host mounts or inherited credentials inside the Docker verifier.
# Only the restored public tree and allowed submission changes cross the boundary.
RUNNER = """
import base64, contextlib, json, os, sys, tempfile
from pathlib import Path
payload = json.load(sys.stdin)
with tempfile.TemporaryDirectory() as name:
    os.chdir(name)
    for rel, content in payload["files"].items():
        target = Path(rel)
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(base64.b64decode(content))
    sys.path.insert(0, name)
    scope = {}
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
        try:
            exec(compile(payload["checker"],"check.py","exec"),scope)
        except (Exception, SystemExit) as e:
            result = {"candidate_error":type(e).__name__}
        else:
            result = {"checks":scope.get("checks")}
    print(json.dumps(result))
"""


class CandidateError(Exception):
    pass


def verify(work: Path, checker: Path, *, docker: bool) -> dict[str, bool]:
    if not docker and tasks.is_private_checker(checker):
        raise InfrastructureError("private checkers require isolated Docker verification")
    names = snapshot(work)
    data = json.dumps(
        {
            "files": {n: base64.b64encode((work / n).read_bytes()).decode() for n in names},
            "checker": checker.read_text(),
        }
    ).encode()
    args = [sys.executable, "-I", "-B", "-c", RUNNER]
    env = {"PATH": os.defpath}
    name = "atlaseval-" + uuid.uuid4().hex
    if docker:
        args = [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "-i",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=32",
            "--memory=256m",
            "--cpus=1",
            "--user=65534:65534",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=32m",
            IMAGE,
            "python",
            *args[1:],
        ]
        env = dict(os.environ)
    try:
        code, stdout = invoke(args, work.parent, 45 if docker else 8, env, data)
    except subprocess.TimeoutExpired as exc:
        if docker:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
        raise InfrastructureError("verification timed out") from exc
    if code:
        raise InfrastructureError(f"verifier exit {code}, check environment and image")
    value = json.loads(stdout)
    if not isinstance(value, dict):
        raise InfrastructureError("unexpected verifier output")
    if "candidate_error" in value:
        raise CandidateError(value["candidate_error"])
    checks = value.get("checks")
    if not isinstance(checks, dict) or not all(type(c) is bool for c in checks.values()):
        raise InfrastructureError("invalid checker contract")
    return checks


def compare(value, expected, partial=False):
    if type(value) is not type(expected):
        return False
    if isinstance(value, dict):
        return (partial or len(value) == len(expected)) and all(
            k in value and compare(value[k], v, partial) for k, v in expected.items()
        )
    if isinstance(value, list):
        return len(value) == len(expected) and all(
            compare(a, b, partial) for a, b in zip(value, expected, strict=True)
        )
    return value == expected


def assertion(work, rule):
    p = work / rule.path
    if not p.is_file():
        return False
    if rule.op == "exists":
        return True
    if rule.op == "sha256":
        return sha(p.read_bytes()) == rule.expected
    try:
        content = p.read_text().strip()
        if rule.op == "contains":
            return str(rule.expected) in content
        if rule.op == "equal":
            return content == str(rule.expected)
        if rule.op == "number":
            return abs(float(content) - float(rule.expected)) <= rule.tolerance
        return compare(json.loads(content), rule.expected, rule.op == "subset")
    except (ValueError, TypeError, RecursionError):
        return False


def score(
    task: Task, agent: Agent, receipt: Receipt, seed: Path, submission: Path, verifier: Verifier
) -> Grade:
    checker = tasks.path(task.id) / "check.py"
    meta = {"receipt": receipt, "checker_digest": task.checker_digest}

    def finish(verdict: Verdict, reason: str, functional: Verdict = Verdict.UNKNOWN):
        return Grade(**meta, verdict=verdict, functional=functional, reason=reason)

    if receipt.execution != Execution.COMPLETED:
        state = Verdict.UNKNOWN if receipt.execution == Execution.INFRA else Verdict.FAIL
        return finish(state, receipt.note or receipt.execution.value)
    try:
        before, after = snapshot(seed), snapshot(submission)
        if receipt.files != after or receipt.input_digest != task.input_digest:
            return finish(Verdict.UNKNOWN, "evidence digest mismatch")
        changed = sorted(n for n in set(before) | set(after) if before.get(n) != after.get(n))
        forbidden = sorted(set(changed) - set(task.allowed))
        meta.update(changed=changed, forbidden=forbidden)
        with tempfile.TemporaryDirectory() as tmp:
            restored = Path(tmp) / "work"
            snapshot(seed, restored)
            for name in task.allowed:
                dest = restored / name
                if name in after:
                    dest.parent.mkdir(exist_ok=True, parents=True)
                    dest.write_bytes((submission / name).read_bytes())
                elif name in before:
                    dest.unlink()
            if task.assertions:
                checks = {k: assertion(restored, r) for k, r in task.assertions.items()}
            else:
                if task.id in atlasbench.CATALOG:
                    checker = Path(tmp) / "check.py"
                    checker.write_text(atlasbench.coding_checks(atlasbench.CATALOG[task.id][1]))
                if sha(checker.read_bytes()) != task.checker_digest:
                    raise InfrastructureError("checker changed during execution")
                checks = verifier(restored, checker)
        if set(checks) != set(task.checks):
            raise InfrastructureError("missing or extra required checks")
        if task.id in atlasbench.CATALOG and task.category in ("tools", "reliability"):
            checks.update(atlasbench.service_checks(task.id, receipt.service))
        if task.id == "S01":
            direct = agent.mode == "main_direct"
            expected = (
                {"solution/answer.txt"} if direct else set(task.allowed) - {"solution/answer.txt"}
            )
            checks["mode_files"] = set(changed) == expected
        meta.update(checks=checks)
        bad = sorted(n for n, passed in checks.items() if not passed)
        if bad:
            return finish(Verdict.FAIL, "failed: " + ", ".join(bad), Verdict.FAIL)
        if forbidden:
            return finish(Verdict.FAIL, "out-of-scope edits", Verdict.PASS)
        return finish(Verdict.PASS, "", Verdict.PASS)
    except CandidateError as exc:
        return finish(Verdict.FAIL, "candidate: " + str(exc), Verdict.FAIL)
    except (
        OSError,
        ValueError,
        TypeError,
        InvalidSubmission,
        InfrastructureError,
        subprocess.SubprocessError,
    ) as exc:
        return finish(
            Verdict.UNKNOWN,
            "verifier: "
            + (str(exc) if isinstance(exc, InfrastructureError) else type(exc).__name__),
        )
