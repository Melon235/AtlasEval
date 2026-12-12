"""One owner of the experiment matrix. No automatic retries or best-of selection."""

import json
import os
import platform
import random
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime
from functools import partial
from importlib.metadata import version
from pathlib import Path

from . import grading, tasks
from .adapters import atlas, fixture, harbor
from .domain import Agent, Execution, Experiment, Receipt, Slot, Task
from .ports import Backend, InfrastructureError, InvalidSubmission, Request, Response
from .storage import fingerprint, read_json, snapshot, write_json

BACKENDS: dict[str, Backend] = {"fixture": fixture.run, "atlas": atlas.run, "harbor": harbor.run}
VERIFIERS = {
    name: partial(grading.verify, docker=name == "docker") for name in ("trusted", "docker")
}


def plan(exp: Experiment) -> list[Slot]:
    rng = random.Random(exp.seed)
    slots = []
    for repeat in range(1, exp.repetitions + 1):
        task_ids = exp.tasks.copy()
        rng.shuffle(task_ids)
        for task in task_ids:
            agents = exp.agents.copy()
            rng.shuffle(agents)
            for agent in agents:
                slots.append(
                    Slot(id=f"t{len(slots) + 1:05d}", agent=agent.name, task=task, repeat=repeat)
                )
    return slots


def event(root: Path, phase: str, slot: Slot, **fields):
    with (root / "events.jsonl").open("a", encoding="utf8") as f:
        f.write(
            json.dumps(
                dict(time=datetime.now(UTC).isoformat(), phase=phase, trial=slot.id, **fields)
            )
            + "\n"
        )


def attempt(
    slot: Slot, exp: Experiment, task: Task, agent: Agent, seed: Path, dest: Path
) -> Receipt:
    files = None
    with tempfile.TemporaryDirectory(prefix="atlaseval-") as tmp:
        scratch = Path(tmp)
        work = scratch / "input" / "workspace"
        start = time.monotonic()
        try:
            snapshot(seed, work)
            req = Request(agent, task.prompt, work, scratch, exp.timeout_seconds, exp.model)
            start = time.monotonic()
            response = BACKENDS[agent.backend](req)
            seconds = time.monotonic() - start
            if response.status == Execution.COMPLETED:
                if response.workspace is None:
                    raise InfrastructureError("missing workspace")
                files = snapshot(response.workspace, dest / "submission")
        except subprocess.TimeoutExpired:
            response = Response(None, Execution.TIMEOUT, note="agent deadline")
        except InvalidSubmission as exc:
            response = Response(None, Execution.ERROR, note=str(exc))
        except (
            OSError,
            InfrastructureError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            response = Response(
                None,
                Execution.INFRA,
                note=str(exc) if isinstance(exc, InfrastructureError) else type(exc).__name__,
            )
        if files is None:
            seconds = time.monotonic() - start
        return Receipt(
            slot=slot,
            execution=response.status,
            note=response.note,
            files=files,
            duration_ms=round(seconds * 1000),
            telemetry=response.telemetry,
            input_digest=task.input_digest,
        )


def new_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]


def execute(exp: Experiment, out: Path, *, live: bool = False) -> Path:
    if any(a.live for a in exp.agents) and not (live and os.environ.get("DEEPSEEK_API_KEY")):
        raise ValueError("live requires --live and DEEPSEEK_API_KEY")
    root = out.resolve() / f"{exp.name}-{new_id()}"
    root.mkdir(parents=True, mode=0o700)
    slots = plan(exp)
    agents = {a.name: a for a in exp.agents}
    seeds = {t: root / "inputs" / t for t in exp.tasks}
    suite = {t: tasks.prepare(t, seeds[t]) for t in exp.tasks}
    manifest = {
        "schema": 1,
        "atlaseval_version": version("atlaseval"),
        "python_version": platform.python_version(),
        "provider_url_digest": fingerprint(
            os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        )
        if exp.agents[0].live
        else None,
        "created": datetime.now(UTC).isoformat(),
        "experiment": exp.model_dump(),
        "tasks": {k: v.model_dump() for k, v in suite.items()},
        "slots": [s.model_dump() for s in slots],
        "verifier_image": grading.IMAGE if exp.verifier == "docker" else None,
    }
    write_json(root / "manifest.json", manifest)
    for slot in slots:
        task, agent, seed = suite[slot.task], agents[slot.agent], seeds[slot.task]
        dest = root / "trials" / slot.id
        event(root, "started", slot)
        receipt = attempt(slot, exp, task, agent, seed, dest)
        write_json(dest / "receipt.json", receipt)
        event(root, "executed", slot, status=receipt.execution)
        grade = grading.score(
            task, agent, receipt, seed, dest / "submission", VERIFIERS[exp.verifier]
        )
        write_json(dest / "grade.json", grade)
        event(root, "scored", slot, verdict=grade.verdict)
    return root


def regrade(root: Path, *, trust_local: bool = False) -> Path:
    """Re-evaluate sealed artifacts without calling any agent or trusting a stored script."""
    manifest = read_json(root / "manifest.json")
    exp = Experiment.model_validate(manifest["experiment"])
    agents = {a.name: a for a in exp.agents}
    if trust_local and exp.verifier != "trusted":
        raise ValueError("cannot downgrade isolated submissions to trusted verification")
    mode = "trusted" if trust_local else "docker"
    output = root / "regrades" / new_id()
    output.mkdir(parents=True)
    write_json(
        output / "revision.json", {"verifier": mode, "manifest_digest": fingerprint(manifest)}
    )
    with tempfile.TemporaryDirectory() as tmp:
        suite = {t: tasks.prepare(t, Path(tmp) / t) for t in exp.tasks}
        for item in manifest["slots"]:
            slot = Slot.model_validate(item)
            path = root / "trials" / slot.id
            if not (path / "receipt.json").exists():
                continue
            receipt = Receipt.model_validate(read_json(path / "receipt.json"))
            task = suite[slot.task]
            if (
                receipt.slot != slot
                or task.input_digest
                != Task.model_validate(manifest["tasks"][slot.task]).input_digest
            ):
                raise ValueError("slot or input identity changed")
            grade = grading.score(
                task,
                agents[slot.agent],
                receipt,
                Path(tmp) / slot.task,
                path / "submission",
                VERIFIERS[mode],
            )
            write_json(output / "trials" / slot.id / "grade.json", grade)
    return output
