"""Terminal-Bench 2.0. Read data only. Harbor owns execution and verification."""

import re
import tomllib
from collections import Counter
from pathlib import Path

from ..storage import fingerprint, sha
from .protocol import (
    Case,
    Dataset,
    Observation,
    Options,
    Run,
    Scope,
    directory,
    document,
    identifier,
    regular,
    required,
    reward,
    select,
)


def _checksum(root: Path) -> str:
    """Harbor 0.28 Task.checksum uses the dirhash name+data SHA-256 protocol.

    Limit to its plain file subset. Never silently guess ignore or symlink semantics.
    """
    size = count = 0

    def visit(path: Path, depth=0):
        nonlocal size, count
        entries = []
        for item in path.iterdir():
            count += 1
            if depth > 64 or count > 50000 or item.is_symlink() or item.name == ".harborignore":
                raise ValueError("unsupported Harbor tree, link, depth or ignore rules")
            if item.is_dir():
                child = visit(item, depth + 1)
                if not child:
                    continue
                value = "dirhash:" + child
            else:
                contents = regular(item)
                size += len(contents)
                if size > 1024**3:
                    raise ValueError("Harbor task exceeds 1 GiB")
                value = "data:" + sha(contents)
            entries.append(value + "\0name:" + item.name)
        return sha("\0\0".join(sorted(entries)).encode()) if entries else ""

    return visit(root)


def _case(path: Path) -> Case:
    directory(path)
    key = identifier(path.name)
    digest = _checksum(path)
    config = tomllib.loads(regular(path / "task.toml").decode())
    name = config.get("task", {}).get("name", key)
    if name not in (key, "terminal-bench/" + key) or config.get("steps"):
        raise ValueError("expected a single-step Terminal-Bench task matching its directory")
    if not config.get("environment", {}).get("docker_image"):
        required(regular(path / "environment/Dockerfile").decode())
    required(regular(path / "tests/test.sh").decode())
    instruction = regular(path / "instruction.md").decode()
    lines = instruction.split("\n")
    while lines and re.fullmatch(r"(?i)(<!--.*canary.*-->|#.*canary.*)", lines[0].strip()):
        lines.pop(0)
    return Case(
        key, digest, {"instruction": required("\n".join(lines).lstrip("\n"))}, {"task_name": name}
    )


def _files(path: Path):
    if path.is_file():
        return [path]
    directory(path)
    trials = []
    for child in sorted(path.iterdir()):
        if child.is_symlink():
            raise ValueError("linked Harbor job entry")
        if child.is_dir() and (child / "result.json").exists():
            trials.append(child / "result.json")
    # An individual trial directory is also accepted. Never read the job
    # summary as if it were an additional trial.
    return trials or [path / "result.json"]


class TerminalBench:
    name = "terminal-bench"
    default_split = "all"
    runner = "harbor"
    metric = "mean_reward"
    binding = "task_name+harbor_checksum"

    def load(self, source: Path, scope: Scope, ids: list[str]) -> Dataset:
        if scope.domain or scope.split != "all":
            raise ValueError("Terminal-Bench requires split all and no domain")
        directory(source)
        if (source / "task.toml").is_file():
            paths = {source.name: source}
        else:
            paths = {
                p.name: p
                for p in source.iterdir()
                if not p.is_symlink() and p.is_dir() and (p / "task.toml").is_file()
            }
            if any(p.is_symlink() for p in source.iterdir()):
                raise ValueError("linked task in Harbor dataset")
        cases = {k: _case(paths[k]) for k in select(set(paths), ids)}
        return Dataset(scope, fingerprint({k: v.digest for k, v in cases.items()}), cases)

    def command(self, data: Dataset, source: Path, opt: Options) -> list[str]:
        if opt.predictions or opt.user_model:
            raise ValueError("Terminal-Bench does not accept predictions or a user model")
        args = [
            "harbor",
            "run",
            "--path",
            str(source.resolve()),
            "--agent",
            opt.agent,
            "--env",
            "docker",
            "--n-concurrent",
            "1",
            "--max-retries",
            "0",
            "--n-samples",
            str(data.scope.samples),
            "--job-name",
            opt.run_id,
        ]
        if opt.model:
            args.extend(["--model", opt.model])
        if not (source / "task.toml").is_file():
            for key in data.cases:
                args.extend(["--include-task-name", key])
        return args

    def results(self, data: Dataset, path: Path) -> Run:
        aliases = {c.metadata["task_name"]: k for k, c in data.cases.items()}
        counts = Counter()
        trials, native_ids, identities, conditions = set(), set(), set(), set()
        observations = []
        for file in _files(path):
            row, digest = document(file)
            key = aliases.get(row["task_name"])
            if key is None or row["task_checksum"] != data.cases[key].digest:
                raise ValueError("unknown Harbor task or task checksum mismatch")
            trial = required(row["trial_name"])
            native_id = required(row.get("id", trial))
            if trial in trials or native_id in native_ids or row.get("step_results"):
                raise ValueError("duplicate or multi-step Harbor trial")
            trials.add(trial)
            native_ids.add(native_id)
            config = row.get("config") or {}
            if (
                config.get("install_only")
                or (config.get("verifier") or {}).get("disable")
                or config.get("extra_instructions")
                or config.get("extra_instruction_paths")
            ):
                raise ValueError("expected the original instructions and an enabled verifier")
            controls = {
                k: v
                for k, v in config.items()
                if k.endswith("_multiplier")
                or k in ("environment", "verifier", "user_agent", "override_error_policy")
            }
            timeouts = {
                k: v for k, v in (config.get("agent") or {}).items() if k.endswith("timeout_sec")
            }
            conditions.add(fingerprint([controls, timeouts, row.get("verifier_environment_mode")]))
            agent = row["agent_info"]
            identities.add(
                fingerprint(
                    [required(agent["name"]), agent.get("version"), agent.get("model_info")]
                )
            )
            score = None
            if row.get("exception_info") is not None:
                error = required(row["exception_info"]["exception_type"])
                reason = "agent_timeout" if error == "AgentTimeoutError" else "harness_error"
            else:
                rewards = row["verifier_result"]["rewards"]
                if not isinstance(rewards, dict) or set(rewards) != {"reward"}:
                    raise ValueError("expected the single native Terminal-Bench reward")
                score = reward(rewards["reward"])
                reason = "verified"
            observations.append(Observation(key, counts[key], score, reason, digest))
            counts[key] += 1
        if len(conditions) != 1:
            raise ValueError("mixed Harbor execution or verifier settings")
        if len(identities) != 1:
            raise ValueError("mixed Harbor agents, versions or models")
        return Run(
            observations,
            fingerprint(sorted(o.evidence for o in observations)),
            identities.pop(),
            conditions.pop(),
        )
