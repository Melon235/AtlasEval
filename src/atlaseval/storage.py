"""Content fingerprints and bounded, regular-file-only artifact snapshots."""

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from pydantic import BaseModel

from .ports import InvalidSubmission


def write_json(path: Path, value) -> None:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")
    os.replace(f.name, path)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf8"))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(value) -> str:
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def snapshot(root: Path, target: Path | None = None) -> dict[str, str]:
    if root.is_symlink() or not root.is_dir():
        raise InvalidSubmission("missing or unsafe workspace")
    if target:
        target.mkdir(parents=True, exist_ok=False)
    files = {}
    size = 0
    count = 0

    def onerror(e):
        raise e

    for directory, dirs, names in os.walk(root, onerror=onerror):
        base = Path(directory)
        count += len(dirs) + len(names)
        if count > 1024:
            raise InvalidSubmission("too many entries")
        for d in list(dirs):
            if (base / d).is_symlink():
                raise InvalidSubmission("link in workspace")
            if (base == root and d == ".git") or d == "__pycache__":
                dirs.remove(d)
        for name in names:
            src = base / name
            rel = src.relative_to(root).as_posix()
            if src.is_symlink() or not src.is_file() or src.stat().st_nlink != 1:
                raise InvalidSubmission("non-regular or linked file")
            size += src.stat().st_size
            if size > 4 * 1024**2 or not rel.isprintable() or "\\" in rel:
                raise InvalidSubmission("workspace too large or unsupported path")
            data = src.read_bytes()
            files[rel] = sha(data)
            if target:
                dest = target / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
    return dict(sorted(files.items()))


def materialize(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))
