from pathlib import Path

import yaml

from .domain import Task
from .storage import fingerprint, materialize, sha, snapshot

ROOT = Path(__file__).parent / "benchmarks"


def path(task_id: str) -> Path:
    return ROOT / task_id.removesuffix("-noise")


def prepare(task_id: str, workspace: Path) -> Task:
    base = path(task_id)
    spec = yaml.safe_load((base / "task.yaml").read_text())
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
