"""Offline benchmark boundary. Native task data and scores never become Atlas Grades."""

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ..storage import sha


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    suite: str
    revision: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")
    split: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,40}$")
    domain: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,40}$")
    samples: int = Field(default=1, ge=1, le=100)
    fixture: bool = False


@dataclass(frozen=True)
class Case:
    key: str
    digest: str
    public: dict
    # Allowlisted, non-instructional metadata, e.g. Harbor's native task name.
    metadata: dict = field(default_factory=dict)

    @property
    def handle(self) -> str:
        return self.metadata.get("handle", self.key)


@dataclass(frozen=True)
class Dataset:
    scope: Scope
    source_digest: str
    cases: dict[str, Case]
    resources: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Observation:
    task: str
    index: int  # zero based, within a task
    reward: float | None
    reason: str
    # Digest of the original file, never a path, transcript or exception message.
    evidence: str


@dataclass(frozen=True)
class Run:
    observations: list[Observation]
    receipt: str
    identity: str | None = None
    # Hashes of run settings affecting comparability, not model/API arguments.
    conditions: str | None = None


@dataclass(frozen=True)
class Options:
    run_id: str
    agent: str
    model: str | None = None
    user_model: str | None = None
    predictions: Path | None = None


class BenchmarkAdapter(Protocol):
    name: str
    runner: str
    metric: str
    binding: str
    default_split: str

    def load(self, source: Path, scope: Scope, ids: list[str]) -> Dataset: ...
    def command(self, data: Dataset, source: Path, opt: Options) -> list[str]: ...
    def results(self, data: Dataset, path: Path) -> Run: ...


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("expected a safe task, run or agent identifier")
    return value


def unique(ids: list[str], validate=identifier) -> set[str]:
    if not isinstance(ids, list):
        raise ValueError("expected a list of task ids")
    keys = {validate(x) for x in ids}
    if len(keys) != len(ids):
        raise ValueError("duplicate task id")
    return keys


def select(available: set[str], ids: list[str], validate=identifier) -> list[str]:
    selected = unique(ids, validate) if ids else available
    if not selected or not selected <= available:
        raise ValueError("empty selection or unknown task in the requested split")
    return sorted(selected)


def required(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("required nonempty text missing")
    return value


def reward(value) -> float:
    if type(value) not in (float, int) or not 0 <= value <= 1:
        raise ValueError("expected a finite numeric reward in [0, 1]")
    return float(value)


def regular(path: Path, limit: int = 256 * 1024**2) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"missing or linked file: {path.name}")
    if path.stat().st_size > limit:
        raise ValueError(f"file exceeds size limit: {path.name}")
    return path.read_bytes()


def directory(path: Path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"missing or linked directory: {path.name}")


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def parse(raw: bytes | str):
    return json.loads(raw, object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite)


def document(path):
    raw = regular(path)
    return parse(raw), sha(raw)


def jsonl(items) -> bytes:
    return b"".join(
        (json.dumps(i, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()
        for i in items
    )


def save_new(out: Path, files: dict[str, bytes]):
    """Never reuse a directory containing an older selection or stale results."""
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, contents in files.items():
        (out / name).write_bytes(contents)


def check_files(root: Path, expected: dict[str, bytes]):
    directory(root)
    if set(expected) != {p.name for p in root.iterdir()}:
        raise ValueError("unexpected or missing artifacts")
    for name, contents in expected.items():
        if regular(root / name) != contents:
            raise ValueError(f"source or artifact changed: {name}")
