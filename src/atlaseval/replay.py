"""Offline re-execution. Never load an adapter, source tree or checker from a run."""

from pathlib import Path
from tempfile import TemporaryDirectory

from . import agent_trace, atlasbench, engine, evidence, report, tasks
from .domain import Agent, Experiment, Fault, GatewayConfig, Task
from .storage import fingerprint, read_json, snapshot, write_json


def parse_rule(value):
    parts = value.split(":")
    if len(parts) not in (2, 3):
        raise ValueError("expected TARGET:EFFECT[:AT]")
    return Fault(target=parts[0], effect=parts[1], at=int(parts[2]) if len(parts) == 3 else 1)


def _spec(root, manifest, exp, grades, trial, clean, inject):
    cfg = exp.gateway
    if (
        not cfg
        or cfg.provider != "offline"
        or cfg.bind != "127.0.0.1"
        or cfg.run_cost
        or cfg.budget_account
        or cfg.token_estimator != "bytes"
        or exp.model != "synthetic"
        or exp.cases
        or exp.verifier != "trusted"
        or any(a.kind != "lab" for a in exp.agents)
        or any(
            t not in atlasbench.CATALOG or atlasbench.CATALOG[t][0] not in ("tools", "reliability")
            for t in exp.tasks
        )
    ):
        raise ValueError(
            "replay only supports built-in offline lab tools/reliability runs without shared caps; use trace for other runs"
        )
    budget = read_json(root / "budget.json")
    if budget.get("uncertain") is not False or budget.get("unsettled") != 0:
        raise ValueError("unsettled source ledger")
    if clean and inject:
        raise ValueError("--clean and --inject are mutually exclusive")
    selected = [g for g in grades if trial is None or trial == g.receipt.slot.id]
    if not selected:
        raise ValueError("unknown trial")
    names = {g.receipt.slot.agent for g in selected}
    chosen = {g.receipt.slot.task for g in selected}
    ids = [t for t in exp.tasks if t in chosen]
    by_name = {a.name: a for a in exp.agents}
    rules = {t: exp.task_faults.get(t, atlasbench.intervention(t)) for t in ids}
    for g in selected:
        r = g.receipt
        if g.verdict == "unknown" or r.service.get("usage_complete") is not True:
            raise ValueError("incomplete trial evidence")
        expected = [*rules[r.slot.task], *by_name[r.slot.agent].faults]
        if r.service.get("fault_rules") != [f.model_dump() for f in expected]:
            raise ValueError("recorded fault schedule differs from source")
    with TemporaryDirectory() as tmp:
        for t in ids:
            seed = Path(tmp) / t
            generated = tasks.prepare(t, seed)
            if (
                Task.model_validate(manifest["tasks"][t]) != generated
                or fingerprint(snapshot(seed)) != manifest["input_files_sha256"][t]
            ):
                raise ValueError("current task or checker does not match source")
    agents = [
        Agent(
            name=a.name,
            kind="lab",
            options=a.options,
            limits=a.limits,
            faults=[] if clean or inject else a.faults,
        )
        for a in exp.agents
        if a.name in names
    ]
    if clean or inject:
        rules = {t: inject for t in ids}
    gateway = GatewayConfig(**cfg.model_dump(exclude={"key_env", "url_env", "docker_host"}))
    spec = Experiment(
        name="replay",
        model="synthetic",
        seed=exp.seed,
        verifier="trusted",
        tasks=ids,
        agents=agents,
        gateway=gateway,
        task_faults=rules,
        timeout_seconds=exp.timeout_seconds,
        repetitions=1 if trial else exp.repetitions,
        jobs=min(exp.jobs, 4),
    )
    return spec, selected


def _semantic(g, *, old):
    """Compare observed calls, decisions and effects, excluding clocks and fresh slot IDs."""
    r = g.receipt
    fields = {
        "kind",
        "name",
        "status",
        "source",
        "signature",
        "sent",
        "received",
        "cached",
        "diagnostic_code",
    }
    if not old:
        fields.update({"fault_effect", "fault_at", "http_status"})
    return dict(
        verdict=g.verdict,
        functional=g.functional,
        execution=r.execution,
        checks=fingerprint(g.checks),
        files=fingerprint(r.files),
        tokens=r.telemetry.tokens,
        calls=fingerprint([s.model_dump(include=fields) for s in r.trace]),
        operations=fingerprint(r.service.get("operations")),
        effects=fingerprint(r.service.get("effects")),
        duplicate_effects=r.service.get("duplicate_effects"),
    )


def replay(root: Path, *, out=None, trial=None, clean=False, inject=()):
    if out and out.resolve().is_relative_to(root.resolve()):
        raise ValueError("choose an output directory outside the source run")
    manifest, exp, grades = evidence.verify(root)
    spec, selected = _spec(root, manifest, exp, grades, trial, clean, list(inject))
    mode = "clean" if clean else "inject" if inject else "exact"
    dest = engine.execute(spec, out or root.resolve().parent)
    current, _, results = evidence.verify(dest)
    report.render(dest)

    def key(g):
        s = g.receipt.slot
        return s.agent, s.task, 1 if trial else s.repeat

    originals = {key(g): g for g in selected}
    comparisons = {}
    old = manifest.get("atlaseval_version", "").startswith("0.7.")
    for result in results:
        original = originals[key(result)]
        before, after = (_semantic(g, old=old) for g in (original, result))
        differences = sorted(k for k in before if before[k] != after[k])
        comparisons[result.receipt.slot.id] = dict(
            source_trial=original.receipt.slot.id,
            source_verdict=original.verdict,
            verdict=result.verdict,
            same=not differences,
            differences=differences,
            before_sha256=fingerprint(before),
            after_sha256=fingerprint(after),
        )
    viewer, stats = agent_trace.publish(dest, comparisons=comparisons)
    summary = dict(
        schema="atlaseval.replay.v1",
        mode=mode,
        source_manifest_sha256=fingerprint(manifest),
        manifest_sha256=fingerprint(current),
        source_version=manifest["atlaseval_version"],
        version=current["atlaseval_version"],
        same_engine=manifest["engine_digest"] == current["engine_digest"],
        trials=len(results),
        same=sum(c["same"] for c in comparisons.values()),
        unknown=stats["verdicts"].get("unknown", 0),
        interventions=stats["interventions"],
        viewer=str((viewer / "report.html").relative_to(dest)),
        comparisons=comparisons,
    )
    write_json(dest / "replay.json", summary)
    return dest, summary
