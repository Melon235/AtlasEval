"""Public Git snapshots, bounded workspace delivery and native SWE-bench grading."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from ..adapters import atlas, generic, harbor
from ..adapters.process import invoke
from ..domain import GitSource, relative
from ..ports import InfrastructureError, Request
from ..sources import Tree, resolve
from ..storage import fingerprint, sha, write_json
from .protocol import Dataset, directory, jsonl, regular
from .swe import SWEBench, _records


def environment(root):
    # A trusted host is still isolated from provider keys, ambient Git config,
    # credential helpers and the user's CLI login directories.
    return dict(
        PATH=os.environ["PATH"],
        HOME=str(root),
        LANG="C.UTF-8",
        PYTHONDONTWRITEBYTECODE="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        HARBOR_DISABLE_TELEMETRY="1",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
    )


def repository(case, root: Path) -> Tree:
    directory(root)
    path = root.resolve() / case.public["repo"]
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("repository escaped repo root")
    directory(path)
    return resolve(GitSource(repo_env="REPO_ROOT", commit=case.public["base_commit"]), local=path)


def inspect_tree(root: Path) -> Tree:
    directory(root)
    files = {}
    total = 0

    def fail(error):
        raise error

    for here, dirs, names in os.walk(root, onerror=fail):
        current = Path(here)
        for d in list(dirs):
            directory(current / d)
            if d == "__pycache__" or (current == root and d == ".git"):
                dirs.remove(d)
                continue
            relative((current / d).relative_to(root).as_posix())
        for name in names:
            path = current / name
            key = relative(path.relative_to(root).as_posix())
            raw = regular(path, 128 * 1024**2)
            total += len(raw)
            if total > 128 * 1024**2 or len(files) >= 20000:
                raise ValueError("workspace exceeds 20,000 files or 128 MiB")
            files[key] = ("100755" if path.stat().st_mode & 0o111 else "100644", raw)
    return Tree(
        files, {"source_sha256": fingerprint({k: (m, sha(b)) for k, (m, b) in files.items()})}
    )


def patch(before: Tree, after: Tree, root: Path) -> str:
    """Create a diff in a separate empty Git database, never in an Agent checkout."""
    root.mkdir()
    env = environment(root)

    def git(*args):
        try:
            return subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=root,
                env=env,
                timeout=30,
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
            ).stdout
        except subprocess.CalledProcessError as exc:
            raise InfrastructureError("failed to construct Git patch") from exc

    git("init", "-q", "--template=")
    before.export(root / "work")
    # Keep Git metadata outside the replacement tree. No repo config, hooks
    # or previous history are present. Ignore transport-only executable-bit changes.
    env["GIT_WORK_TREE"] = str(root / "work")
    env["GIT_DIR"] = str(root / ".git")
    git("add", "-f", "--all", "--", ".")
    tree = git("write-tree").decode().strip()
    shutil.rmtree(root / "work")
    normalized = {
        k: (before.files[k][0] if k in before.files else mode, raw)
        for k, (mode, raw) in after.files.items()
    }
    Tree(normalized, {}).export(root / "work")
    git("add", "-f", "--all", "--", ".")
    raw = git(
        "diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", "--binary", tree
    )
    if len(raw) > 8 * 1024**2:
        raise ValueError("patch exceeds 8 MiB")
    return raw.decode()


def perform(req: Request):
    backend = {
        "atlas": atlas.run,
        "qwen": harbor.run,
        "kimi": harbor.run,
        "command": generic.external,
    }
    return backend[req.agent.kind](req)


def grade_patch(data: Dataset, source: Path, prediction: dict, root: Path, timeout: int):
    """Score just the current instance. The private row enters only the verifier."""
    root.mkdir()
    key = prediction["instance_id"]
    rows, digest = _records(source)
    if digest != data.source_digest:
        raise ValueError("dataset changed before grading")
    write_json(root / "instances.json", [rows[key]])
    (root / "predictions.jsonl").write_bytes(jsonl([prediction]))
    name = prediction["model_name_or_path"]
    # Native Docker container names include the run ID. Two agents can work
    # on the same instance concurrently, even across independent campaigns.
    run_id = "ae-" + uuid4().hex[:16]
    args = [
        os.getenv("SWE_BENCH_PYTHON", sys.executable),
        "-I",
        "-m",
        SWEBench.runner,
        "--dataset_name",
        str(root / "instances.json"),
        "--predictions_path",
        str(root / "predictions.jsonl"),
        "--instance_ids",
        key,
        "--split",
        data.scope.split,
        "--run_id",
        run_id,
        "--max_workers",
        "1",
    ]
    code, _ = invoke(args, root, timeout, environment(root), terminate_grace=5)
    reports = (
        root / f"logs/evaluation/{run_id}/results.json",
        root / f"logs/run_evaluation/{run_id}/results.json",
        root / f"{name}.{run_id}.json",
    )
    files = [p for p in reports if p.is_file()]
    if code or len(files) != 1:
        raise InfrastructureError("SWE-bench verifier unavailable or missing report")
    scope = data.scope.model_copy(update={"samples": 1})
    native = SWEBench().results(Dataset(scope, digest, {key: data.cases[key]}), files[0])
    if len(native.observations) != 1:
        raise InfrastructureError("missing SWE-bench instance")
    return native.observations[0]
