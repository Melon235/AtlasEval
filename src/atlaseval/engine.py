"""One owner of the experiment matrix. No automatic retries or best-of selection."""

import json
import os
import platform
import random
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from functools import partial
from importlib.metadata import version
from pathlib import Path

from . import grading, sources, tasks
from .adapters import atlas, fixture, generic, harbor
from .budget import reserve
from .domain import Agent, Execution, Experiment, Receipt, Slot, Task
from .evidence import seal
from .execution import authorize, dispatch, normalize
from .gateway import Ledger
from .ports import Backend, InfrastructureError, InvalidSubmission, Request, Response
from .storage import fingerprint, read_json, snapshot, write_json
from .trace import analyze

BACKENDS: dict[str, Backend] = {
    "fixture": fixture.run,
    "atlas": atlas.run,
    "harbor": harbor.run,
    "command": generic.external,
    "http": generic.external,
    "chat": generic.external,
    "lab": generic.lab,
}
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
    slot: Slot,
    exp: Experiment,
    task: Task,
    agent: Agent,
    seed: Path,
    dest: Path,
    ledger=None,
    backends=None,
    tree: sources.Tree | None = None,
) -> Receipt:
    files = None
    service = {}
    req = None
    with tempfile.TemporaryDirectory(prefix="atlaseval-") as tmp:
        scratch = Path(tmp)
        work = scratch / "input" / "workspace"
        start = time.monotonic()
        try:
            snapshot(seed, work)
            req = Request(
                agent,
                task.prompt,
                work,
                scratch,
                exp.timeout_seconds,
                exp.model,
                task.id,
                task_faults=exp.task_faults.get(task.id),
                source_root=tree.export(scratch / "source") if tree else None,
                new_paths=tuple(n for n in task.allowed if not (work / n).exists()),
                write_paths=tuple(task.allowed),
                key_env=exp.gateway.key_env if exp.gateway else "DEEPSEEK_API_KEY",
            )
            start = time.monotonic()
            response, service = dispatch(req, (backends or BACKENDS)[agent.backend], ledger)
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
            service=service,
            trace=normalize(slot, req, response, round(seconds * 1000)) if req else [],
            duration_ms=round(seconds * 1000),
            telemetry=response.telemetry,
            input_digest=task.input_digest,
        )


def new_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]


def engine_digest():
    return fingerprint(
        {
            str(p.relative_to(Path(__file__).parent)): fingerprint(p.read_text())
            for p in Path(__file__).parent.rglob("*.py")
        }
    )


def execute(
    exp: Experiment,
    out: Path,
    *,
    live: bool = False,
    allow_command: bool = False,
    shard: tuple[int, int] = (1, 1),
    isolate_usage: bool = False,
    continuation=None,
) -> Path:
    backends = BACKENDS.copy()
    authorize(exp, live, allow_command, backends)
    if exp.verifier != "docker" and any(
        tasks.is_private_checker(tasks.path(t) / "check.py")
        for t in exp.tasks
        if t not in exp.cases
    ):
        raise ValueError("private task bundles require Docker verification")
    index, count = shard
    if not 1 <= index <= count <= len(plan(exp)):
        raise ValueError("shard must be I/N with 1 <= I <= N <= plan size")
    if count > 1 and exp.gateway and exp.gateway.run_cost:
        raise ValueError("a run_cost cap requires one ledger; use --jobs within one run")
    if isolate_usage and not exp.gateway:
        raise ValueError("usage isolation requires a gateway and run_cost")
    if exp.gateway and exp.gateway.provider == "openai":
        from .execution import probe_docker

        probe_docker(exp)
    trees, identities = sources.prepare(exp, allow_command)
    config = exp.gateway
    if continuation and config:
        # The immutable matrix retains the original cap. Only the unspent
        # portion may be reserved for the new attempt.
        config = config.model_copy(update={"run_cost": continuation.limit})
    ledger = Ledger(config, isolate_usage=isolate_usage) if config else None
    root = out.resolve() / f"{exp.name}-{new_id()}"
    root.parent.mkdir(parents=True, exist_ok=True)
    # A losing reservation or identity check must not publish a second experiment.
    with ExitStack() as reservations:
        with tempfile.TemporaryDirectory(dir=root.parent, prefix=".prepare-") as tmp:
            stage = Path(tmp) / "run"
            manifest, slots, suite = _prepare(
                stage, exp, identities, shard, isolate_usage, continuation
            )
            digest = fingerprint(manifest)
            reservation = reservations.enter_context(
                reserve(
                    ledger,
                    root.name,
                    predecessor=continuation.predecessor if continuation else None,
                )
            )
            if continuation and not reservation:
                # A single successor for unmetered runs, even with concurrent CLI processes.
                with (root.parent / f".resume-{fingerprint(continuation.seal)}").open("x") as claim:
                    claim.write(root.name)
            write_json(
                stage / "checkpoint.json",
                dict(
                    manifest_sha256=digest,
                    reservation_id=reservation,
                    owner=os.getpid(),
                    host=fingerprint(platform.node()),
                    limit=config.run_cost if config else None,
                ),
            )
            stage.rename(root)
        selected = slots[index - 1 :: count]
        try:
            _run_slots(root, exp, selected, suite, trees, backends, ledger, digest, continuation)
        finally:
            if ledger:
                with ledger.lock:
                    write_json(
                        root / "budget.json",
                        {
                            "spent_estimate": ledger.spent,
                            "budget_account": ledger.config.budget_account,
                            "reservation_id": reservation,
                            "currency": ledger.config.currency,
                            "unsettled": ledger.held,
                            "isolated_hold": ledger.quarantined if ledger.isolate_usage else 0,
                            "uncertain": ledger.uncertain,
                            "limit": ledger.config.run_cost,
                        },
                    )
    seal(root, manifest, selected)
    return root


def _prepare(root, exp, identities, shard, isolate_usage, continuation):
    root.mkdir(parents=True, mode=0o700)
    slots = plan(exp)
    seeds = {t: root / "inputs" / t for t in exp.tasks}
    suite = {t: tasks.prepare(t, seeds[t], exp.cases) for t in exp.tasks}
    if exp.study:
        exp.study.check_split({t: task.problem for t, task in suite.items()})
    manifest = {
        "schema": 3,
        "identities": identities,
        "input_files_sha256": {t: fingerprint(snapshot(seed)) for t, seed in seeds.items()},
        "client_image": os.environ.get("ATLAS_EVAL_CLIENT_IMAGE")
        if any(a.kind in {"qwen", "kimi"} for a in exp.agents)
        else None,
        "shard": list(shard),
        "matrix_digest": fingerprint([exp.model_dump(), [t.model_dump() for t in suite.values()]]),
        "engine_digest": engine_digest(),
        "atlaseval_version": version("atlaseval"),
        "python_version": platform.python_version(),
        "provider_url_digest": fingerprint(
            os.environ.get(
                exp.gateway.url_env if exp.gateway else "DEEPSEEK_BASE_URL",
                "https://api.deepseek.com",
            )
        )
        if exp.gateway and exp.gateway.provider == "openai"
        else None,
        "created": datetime.now(UTC).isoformat(),
        "experiment": exp.model_dump(),
        "tasks": {k: v.model_dump() for k, v in suite.items()},
        "slots": [s.model_dump() for s in slots],
        "verifier_image": grading.IMAGE if exp.verifier == "docker" else None,
    }
    if isolate_usage:
        manifest["isolate_usage"] = True
    if continuation:
        manifest["recovery"] = continuation.bind(manifest)
        continuation.reuse(root)
    write_json(root / "manifest.json", manifest)
    return manifest, slots, suite


def _run_slots(root, exp, selected, suite, trees, backends, ledger, digest, continuation):
    agents = {a.name: a for a in exp.agents}

    def run_slot(slot):
        task, agent, seed = suite[slot.task], agents[slot.agent], root / "inputs" / slot.task
        dest = root / "trials" / slot.id
        if ledger and ledger.defer_trial():
            event(root, "deferred", slot)
            receipt = Receipt(
                slot=slot,
                execution=Execution.INFRA,
                note="previous usage unavailable",
                input_digest=task.input_digest,
                duration_ms=0,
            )
        else:
            write_json(dest / "started.json", {"manifest": digest, "slot": slot.id})
            event(root, "started", slot)
            receipt = attempt(
                slot, exp, task, agent, seed, dest, ledger, backends, trees.get(agent.name)
            )
        write_json(dest / "receipt.json", receipt)
        write_json(
            dest / "checkpoint.json",
            {"manifest": digest, "receipt": fingerprint(receipt.model_dump(mode="json"))},
        )
        event(root, "executed", slot, status=receipt.execution)
        grade = grading.score(
            task, agent, receipt, seed, dest / "submission", VERIFIERS[exp.verifier]
        )
        write_json(dest / "grade.json", grade)
        persist_analysis(dest, grade, task, exp)
        write_json(
            dest / "checkpoint.json",
            {"manifest": digest, "grade": fingerprint(grade.model_dump(mode="json"))},
        )
        event(root, "scored", slot, verdict=grade.verdict)

    todo = selected
    if continuation:
        todo = [s for s in selected if s.id in continuation.selected]
        for s in selected:
            if s.id not in continuation.selected:
                event(root, "reused", s)
    with ThreadPoolExecutor(max_workers=exp.jobs) as pool:
        list(pool.map(run_slot, todo))


def persist_analysis(dest, grade, task, exp):
    write_json(
        dest / "analysis.json",
        analyze(grade, task, exp.gateway.context_window if exp.gateway else None),
    )
    spans = [*grade.receipt.trace]
    trace = [{"trace_id": grade.receipt.slot.id, **s.model_dump(exclude_none=True)} for s in spans]
    (dest / "trace.jsonl").write_text("".join(json.dumps(row) + "\n" for row in trace))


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
        suite = {t: tasks.prepare(t, Path(tmp) / t, exp.cases) for t in exp.tasks}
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
            persist_analysis(output / "trials" / slot.id, grade, task, exp)
    return output
