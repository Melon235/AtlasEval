import os
from pathlib import Path

import yaml

from . import atlasbench
from .domain import Case, Task, relative
from .storage import fingerprint, materialize, sha, snapshot

ROOT = Path(__file__).parent / "benchmarks"


def path(task_id: str) -> Path:
    name = task_id.removesuffix("-noise")
    bundled = ROOT / name
    extra = os.environ.get("ATLAS_EVAL_TASK_ROOT")
    if not extra or bundled.exists() or task_id in atlasbench.CATALOG:
        return bundled
    base = Path(extra).resolve()
    external = base / name
    if not name or external.parent != base or external.is_symlink():
        raise ValueError("invalid private task path")
    return external


def is_private_checker(checker: Path) -> bool:
    extra = os.environ.get("ATLAS_EVAL_TASK_ROOT")
    return bool(extra and checker.resolve().is_relative_to(Path(extra).resolve()))


def prepare(task_id: str, workspace: Path, cases: dict[str, Case] | None = None) -> Task:
    case = (cases or {}).get(task_id)
    if task_id in atlasbench.CATALOG:
        if case:
            raise ValueError("cannot shadow built-in task")
        case = atlasbench.generate(task_id)
    if case:
        workspace.mkdir(parents=True)
        for n, v in case.inputs.items():
            dst = workspace / n
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(v)
        coding = task_id in atlasbench.CATALOG and task_id.startswith("coding")
        checks = ["edges", "mixed", "generated"] if coding else sorted(case.assertions)
        return Task(
            id=task_id,
            problem=task_id,
            prompt=case.prompt,
            allowed=sorted({a.path for a in case.assertions.values()}),
            checks=checks,
            category=case.category,
            difficulty=case.difficulty,
            required_evidence=case.required_evidence,
            assertions={} if coding else case.assertions,
            input_digest=fingerprint([case.prompt, snapshot(workspace)]),
            checker_digest=sha(atlasbench.coding_checks(int(task_id[-2:])).encode())
            if coding
            else fingerprint(case.model_dump()["assertions"]),
        )
    base = path(task_id)
    if base.parent != ROOT:
        # A private bundle is configured by the operator, never by a run manifest.
        snapshot(base)
    spec = yaml.safe_load((base / "task.yaml").read_text())
    if base.parent != ROOT:
        for target in spec["allowed"]:
            relative(target)
        if task_id.endswith("-noise"):
            raise ValueError("private overlays are unsupported")
    materialize(base / "workspace", workspace)
    if task_id.endswith("-noise"):
        overlay = base / "noise"
        # Packaging tools may hardlink trusted resources into a virtualenv.
        # Copy them into fresh inodes before enforcing submission invariants.
        if not overlay.is_dir():
            raise ValueError("missing noise variant")
        for src in overlay.rglob("*"):
            if not src.is_file():
                continue
            name = src.relative_to(overlay)
            dest = workspace / name
            if dest.exists():
                raise ValueError("noise overlay must not replace any existing input")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
    return Task(
        id=task_id,
        problem=base.name,
        variant="clean" if task_id == base.name else "noise",
        input_digest=fingerprint([spec, snapshot(workspace)]),
        checker_digest=sha((base / "check.py").read_bytes()),
        **spec,
    )
