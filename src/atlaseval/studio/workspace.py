"""Own Studio-created results, with immutable inputs and a narrow offline run contract."""

import re
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, TypeAdapter, model_validator

from ..calibration.common import Digest, Strict, read, separate
from ..domain import Agent, Experiment, Name
from ..engine import execute
from ..external.protocol import jsonl
from ..office import run as office
from ..office.contract import Adapter, Route, Scenario
from ..office.controls import exercise
from ..office.criteria import CHECKS, LEVELS, QUALITY
from ..office.harness import ClientSpec
from ..office.protocols import Client, Session
from ..office.report import CASES
from ..office.world import Office
from ..open_tasks import Rubric
from ..report import render
from ..storage import fingerprint, write_json
from .projection import TASKS, project, revision

TaskID = Literal["A01", "A02", "A02-noise", "A03", "H01", "H02"]
Control = Literal["reference", "partial", "noop"]
Title = Annotated[str, Field(min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Suite(Strict):
    kind: Literal["suite"]
    title: Title
    tasks: list[TaskID] = Field(min_length=1, max_length=6)
    agents: list[Control] = Field(min_length=1, max_length=3)
    repeats: int = Field(ge=1, le=3)


class Matrix(Strict):
    kind: Literal["matrix"]
    title: Title


class Replay(Strict):
    kind: Literal["replay"]
    title: Title
    case: Scenario
    adapter: Adapter
    no_state: bool = False
    route: Route = "direct"
    script: str | None = Field(default=None, min_length=1, max_length=65536)


class Regrade(Strict):
    kind: Literal["regrade"]
    parent: Name
    rubric: Rubric


class Verify(Strict):
    kind: Literal["verify"]
    parent: Name


class Catalog(Strict):
    kind: Literal["catalog"]


class Mount(Strict):
    kind: Literal["mount"]
    key: Digest


class Pin(Strict):
    key: Digest
    digest: Digest


class Entry(Strict):
    title: Title
    time: str
    digest: Digest
    parent: Name | None = None

    @model_validator(mode="after")
    def timestamp(self):
        datetime.fromisoformat(self.time)
        return self


ACTION = TypeAdapter(
    Annotated[
        Suite | Matrix | Replay | Regrade | Verify | Catalog | Mount, Field(discriminator="kind")
    ]
)


def _run_suite(request, tmp):
    exp = Experiment(
        name="studio",
        agents=[Agent(name=kind, kind=kind) for kind in request.agents],
        tasks=request.tasks,
        repetitions=request.repeats,
        jobs=3,
        seed=235,
        verifier="trusted",
    )
    root = execute(exp, tmp, live=False, allow_command=False)
    render(root)
    return root


def _requests(request, tmp):
    if request.script is not None:
        return request.script.encode("utf-8").splitlines()
    session = Session(Office(tmp / "reference.db", request.case), request.adapter)
    exercise(Client(session.welcome(), session.dispatch), request.route)
    return jsonl(msg for msg, _ in session.pairs).splitlines()


def _run(request, temp, dest):
    if not request.title.strip():
        raise ValueError("a run name is required")
    if isinstance(request, Suite):
        _run_suite(request, temp).rename(dest)
    elif isinstance(request, Matrix):
        office.run(dest)
    elif isinstance(request, Replay):
        spec = ClientSpec(
            scenario=request.case,
            adapter=request.adapter,
            capture="no_state" if request.no_state else "full",
            original=None,
        )
        office.run(dest, client=spec, lines=_requests(request, temp))
    else:
        raise ValueError("unsupported operation")


class Workspace:
    """A server only sees sources selected by the operator and its own saved results."""

    def __init__(self, folder: Path, sources=(), library: Path | None = None):
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise ValueError("choose a regular workspace directory")
        self.folder = folder.resolve()
        if library is not None and (library.is_symlink() or not library.is_dir()):
            raise ValueError("choose a regular results library")
        self.library = library.resolve() if library else None
        self.records = {}
        self.paths = {}
        self.warnings = 0
        self.sources = tuple(sources)
        for root in self.sources:
            separate(self.folder, root)
            record = project(root)
            key = "src-" + record["digest"][:24]
            self._add(key, root, record)
        if self.library:
            available = self._candidates()
            for bookmark in sorted(self.folder.glob("source-*.json")):
                try:
                    pin = Pin.model_validate(read(bookmark))
                    if bookmark.name != f"source-{pin.key}.json":
                        raise ValueError("bad bookmark")
                    self._mount(pin.key, available[pin.key][0], expected=pin.digest)
                except (OSError, ValueError, TypeError, AttributeError, KeyError):
                    self.warnings += 1
        revisions = []
        for path in sorted(self.folder.glob("entry-*/meta.json")):
            try:
                if path.parent.is_symlink() or not re.fullmatch(
                    r"entry-[0-9a-f]{32}", path.parent.name
                ):
                    raise ValueError("bad entry")
                entry = Entry.model_validate(read(path))
                if entry.parent:
                    revisions.append((entry, path.parent))
                    continue
                record = project(path.parent / "data")
                self._check_entry(entry, record)
                self._add(path.parent.name, path.parent / "data", record)
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                self.warnings += 1
        for entry, path in sorted(revisions, key=lambda x: x[0].time):
            try:
                source = self.records[entry.parent]
                result = revision(path, self.paths[entry.parent], source["digest"])
                self._check_entry(entry, result)
                source["revisions"].append(result)
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                self.warnings += 1

    @staticmethod
    def _check_entry(entry, result):
        if entry.digest != result["digest"]:
            raise ValueError("stored run has changed")
        result.update(title=entry.title, time=entry.time)

    def _add(self, key, root, record):
        record.update(id=key, revisions=[])
        self.records[key] = record
        self.paths[key] = root

    def _candidates(self):
        """Only immediate subfolders of the operator's library can be selected."""
        if not self.library or self.library.is_symlink():
            return {}
        result = {}
        for base in sorted(self.library.iterdir()):
            if base == self.folder or base.is_symlink() or not base.is_dir():
                continue
            if (base / "manifest.json").is_file() and (base / "seal.json").is_file():
                kind = "native"
            elif (base / "plan.json").is_file() and (base / "trials.jsonl").is_file():
                kind = "office"
            else:
                continue
            if base.name.isprintable():
                result[fingerprint(str(base))] = (base, kind)
        return result

    def _mount(self, key, root, *, expected=None):
        separate(self.folder, root)
        record = project(root)
        ident = "src-" + record["digest"][:24]
        bookmark = self.folder / f"source-{key}.json"
        if expected is None and bookmark.exists():
            current = Pin.model_validate(read(bookmark))
            if current.key != key:
                raise ValueError("wrong bookmark")
            expected = current.digest
        if expected is not None and expected != record["digest"]:
            raise ValueError("saved source has changed")
        if expected is None:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_json(bookmark, Pin(key=key, digest=record["digest"]))
        if ident not in self.records:
            self._add(ident, root, record)
        return self.records[ident]

    def state(self):
        return dict(
            version=version("atlaseval"),
            records=sorted(
                list(self.records.values()), key=lambda r: r["time"] or "", reverse=True
            ),
            warnings=self.warnings,
            cases=CASES,
            checks=CHECKS,
            quality=QUALITY,
            levels=LEVELS,
            tasks=TASKS,
        )

    def verified_snapshot(self):
        """Rebuild all sources and saved regrades before exporting a live workspace."""
        fresh = Workspace(self.folder, self.sources, self.library)
        if self.warnings or fresh.warnings or not self.records or fresh.records != self.records:
            raise ValueError("incomplete or changed workspace")
        return fresh

    def _revise(self, request, staged):
        parent = self.records[request.parent]
        key = request.rubric.revision
        if parent["kind"] != "office" or any(
            r["rubric"]["revision"] == key for r in [parent, *parent["revisions"]]
        ):
            raise ValueError("use a distinct rubric revision")
        write_json(staged / "rubric.json", request.rubric)
        source = self.paths[request.parent]
        office.regrade(
            source, staged / "rubric.json", expected=parent["digest"], out=staged / "data"
        )
        return revision(staged, source, parent["digest"])

    def perform(self, payload):
        request = ACTION.validate_python(payload)
        if isinstance(request, Catalog):
            mounted = {p.resolve() for p in self.paths.values()}
            return dict(
                candidates=[
                    dict(key=k, title=root.name, kind=kind, loaded=root in mounted)
                    for k, (root, kind) in self._candidates().items()
                ]
            )
        if isinstance(request, Mount):
            root, _ = self._candidates()[request.key]
            return {"record": self._mount(request.key, root)}
        if isinstance(request, Verify):
            expected = self.records[request.parent]
            row = project(self.paths[request.parent])
            if row["digest"] != expected["digest"]:
                raise ValueError("source digest changed")
            return {"verified": True, "id": request.parent, "digest": row["digest"]}

        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = "entry-" + uuid4().hex
        with TemporaryDirectory(dir=self.folder, prefix=".pending-") as name:
            temp = Path(name)
            staged = temp / "entry"
            staged.mkdir(mode=0o700)
            if isinstance(request, Regrade):
                parent = request.parent
                result = self._revise(request, staged)
                title = request.rubric.revision
            else:
                parent = None
                _run(request, temp, staged / "data")
                result = project(staged / "data")
                title = request.title.strip()
            entry = Entry(
                title=title,
                time=datetime.now(UTC).isoformat(),
                digest=result["digest"],
                parent=parent,
            )
            write_json(staged / "meta.json", entry)
            self._check_entry(entry, result)
            staged.rename(self.folder / key)
        if parent:
            self.records[parent]["revisions"].append(result)
            return {"record": self.records[parent]}
        self._add(key, self.folder / key / "data", result)
        return {"record": result}

    def bootstrap(self):
        if self.records or self.warnings:
            return
        self.perform(
            dict(
                kind="suite",
                title="编程任务校准",
                tasks=["A01", "A02", "A03", "H01", "H02"],
                agents=["partial", "reference", "noop"],
                repeats=3,
            )
        )
        self.perform(dict(kind="matrix", title="差旅报销 · 场景验收"))
