"""A bounded projection of verified evidence. Event order follows the receipts."""

import json
from collections import Counter
from pathlib import Path

from .diagnosis import inspect_grade
from .domain import Fault
from .evidence import verified_grade, verified_run
from .storage import fingerprint, write_json

_NAMES = frozenset(
    "read worker context write status reader writer final file_read file_write file_edit "
    "json_handoff context_delivery read_file read_many_files write_file replace edit_file list_directory "
    "run_shell_command search_file_content glob grep shell ReadFile WriteFile StrReplaceFile "
    "Read Write Bash Edit grep_search edit Shell Glob Grep ReadMediaFile Task TodoWrite reservation_wait requests time tokens cost run_cost".split()
)
_ERRORS = {"error", "invalid", "fault", "denied"}


def compact(**fields):
    return {k: v for k, v in fields.items() if v is not None}


def _origin(span, agent):
    if span.source == "gateway":
        return "gateway"
    if agent.kind in ("atlas", "atlas-offline") and span.source in (
        "atlas",
        "atlas-main",
        "atlas-dag",
    ):
        return span.source
    if agent.backend == "harbor" and span.source == "atif":
        return "atif"
    return "reported"


def _operations(events, spans, agent, rules):
    ids = Counter(s.span_id for s in spans)
    parents = {}
    pending = {}
    for s in spans:
        source = _origin(s, agent)
        native = source == "atlas-dag" and agent.mode == "planned_dag"
        eid = len(events) + 1
        parent = parents.get((source, s.parent))
        event = compact(
            id=eid,
            kind=s.kind,
            source=source,
            status=s.status,
            name=s.name if s.name in _NAMES else None,
            parent=parent or 1,
            node=s.node_index if native else None,
            step=s.step_index if source == "atif" else None,
            code=s.diagnostic_code if native else None,
            worker_execution=s.worker_execution.model_dump(exclude_none=True)
            if native and s.kind == "worker" and s.worker_execution
            else None,
            recovered=s.recovered if native else None,
            time_ms=s.time_ms,
            duration_ms=s.duration_ms,
            sent=s.sent,
            received=s.received,
            cached=s.cached,
            reasoning_tokens=s.reasoning_tokens,
            effective_max_tokens=s.effective_max_tokens if source == "gateway" else None,
            http_status=s.http_status if source == "gateway" else None,
        )
        if s.parent and s.parent != events[0]["trial"] and not parent:
            event["unresolved_parent"] = True
        if s.span_id and ids[s.span_id] == 1 and s.span_id != events[0]["trial"]:
            parents[source, s.span_id] = eid
        if (native or source == "gateway") and s.fault_effect and s.fault_at:
            for rule in rules:
                if (rule["target"], rule["effect"], rule["at"]) == (
                    s.kind,
                    s.fault_effect,
                    s.fault_at,
                ):
                    event.update(effect=s.fault_effect, at=s.fault_at)
                    rule["event"] = eid
                    rule["state"] = "triggered"
                    if s.fault_effect == "invalid_json":
                        event["status"] = "invalid"
                    break
        if (
            source == "gateway"
            and s.signature
            and s.kind in {"model", "tool", "write", "worker", "context"}
        ):
            # Same request identity, only after an observed failure. A repeated
            # success or a different operation is not evidence of recovery.
            key = (s.kind, s.signature)
            if key in pending and event["status"] in (_ERRORS | {"ok"}):
                event["retry_of"] = pending[key][-1]["id"]
                if event["status"] == "ok":
                    for failed in pending.pop(key):
                        failed.update(recovered=True, recovered_by=eid)
            if event["status"] in _ERRORS:
                pending.setdefault(key, []).append(event)
        events.append(event)


def project(g, agent, grade_sha256):
    r = g.receipt
    t, slot = r.telemetry, r.slot
    cause = inspect_grade(g, agent)
    events = [
        dict(
            id=1,
            kind="agent",
            source="host",
            trial=slot.id,
            status="ok" if r.execution == "completed" else "error",
            duration_ms=r.duration_ms,
        )
    ]
    if (
        agent.kind == "atlas"
        and agent.mode == "planned_dag"
        and (t.planner_attempts or t.plan_digest)
    ):
        events.append(
            compact(
                id=2,
                parent=1,
                kind="plan",
                source="atlas-dag",
                status="ok"
                if t.plan_digest
                else ("error" if cause["stage"] == "planning" else "unknown"),
                attempts=t.planner_attempts,
                nodes=t.planned_nodes,
                waves=t.plan_waves,
                handoff_checked=(t.json_handoff or {}).get("checked"),
                handoff_attempted=(t.json_handoff or {}).get("attempted"),
                handoff_corrected=(t.json_handoff or {}).get("corrected"),
                first_error=t.first_plan_error,
                code=cause["code"] if cause["stage"] == "planning" else None,
            )
        )
    spans = r.trace
    if spans and spans[0].source == "host" and spans[0].kind == "agent":
        spans = spans[1:]
    rules = [
        dict(**Fault.model_validate(rule).model_dump(), state="missed")
        for rule in r.service.get("fault_rules", [])
    ]
    _operations(events, spans, agent, rules)
    # Earlier formats did not record an ordinal for each applied intervention.
    for rule in rules:
        if "event" in rule:
            continue
        if (
            agent.kind == "atlas"
            and rule["target"] == "context"
            and t.graph_observation != "complete"
        ) or any(
            s.kind == rule["target"]
            and s.source == "gateway"
            and s.status == "fault"
            and not s.fault_effect
            for s in spans
        ):
            rule["state"] = "unknown"
    effects = r.service.get("effects")
    duplicates = r.service.get("duplicate_effects")
    events.append(
        compact(
            id=len(events) + 1,
            parent=1,
            kind="artifact",
            effects=len(effects) if isinstance(effects, list) else None,
            duplicate_effects=duplicates if type(duplicates) is int else None,
            source="host",
            status="denied"
            if g.forbidden
            else (
                "error"
                if type(duplicates) is int and duplicates > 0
                else ("unknown" if r.files is None else "ok")
            ),
            changed=len(g.changed),
            forbidden=len(g.forbidden),
        )
    )
    events.append(
        dict(
            id=len(events) + 1,
            parent=1,
            kind="verifier",
            source="verifier",
            status={"fail": "error", "pass": "ok", "unknown": "unknown"}[g.verdict],
            checks=len(g.checks),
            passed=sum(g.checks.values()),
            code=cause["code"],
        )
    )
    return dict(
        schema="atlaseval.trace.v1",
        **slot.model_dump(),
        adapter=agent.kind,
        grade_sha256=grade_sha256,
        verdict=g.verdict,
        execution=r.execution,
        stage=cause["stage"],
        code=cause["code"],
        duration_ms=r.duration_ms,
        tokens=t.tokens,
        faults=rules,
        events=events,
    )


def verified_rows(root: Path, revision=None, *, legacy=False):
    """One validated evidence stream shared by trace and offline assessments."""
    manifest, exp, slots, digest = verified_run(root, revision)
    sealed = manifest.get("schema") == 3
    if not sealed and not (legacy and manifest.get("schema") in (1, 2)):
        raise ValueError("sealed run required (use --legacy for schema 1 or 2)")
    agents = {agent.name: agent for agent in exp.agents}
    rows = []
    for s in slots:
        grade, sha = verified_grade(root / "trials" / s.id, s, manifest["tasks"][s.task], revision)
        rows.append((grade, project(grade, agents[s.agent], sha)))
    evidence_id = fingerprint([digest, [[r["id"], r["grade_sha256"]] for _, r in rows]])
    return manifest, exp, evidence_id, rows


def collect(root: Path, revision=None, *, legacy=False):
    manifest, exp, evidence_id, records = verified_rows(root, revision, legacy=legacy)
    sealed = manifest.get("schema") == 3
    rows = [row for _, row in records]
    events = [e for row in rows for e in row["events"]]
    tools = [e for e in events if e["kind"] in ("tool", "write")]
    summary = dict(
        schema="atlaseval.traces.v1",
        experiment=exp.name,
        evidence_sha256=evidence_id,
        integrity="sealed" if sealed else "legacy",
        regrade_verified=revision is not None,
        trials=len(rows),
        events=len(events),
        tools=len(tools),
        known_tools=sum(e["status"] != "unknown" for e in tools),
        sources=dict(Counter(e["source"] for e in events)),
        verdicts=dict(Counter(r["verdict"] for r in rows)),
        interventions=dict(Counter(f["state"] for r in rows for f in r["faults"])),
        recovered=sum(e.get("recovered") is True for e in events),
    )
    return summary, rows


def publish(root: Path, revision=None, out=None, *, legacy=False, comparisons=None):
    from .engine import new_id

    summary, rows = collect(root, revision, legacy=legacy)
    dest = (out or (revision or root) / "traces") / new_id()
    if any(
        dest.resolve().is_relative_to(base.resolve() / section)
        for base in (root, revision)
        if base
        for section in ("trials", "inputs")
    ):
        raise ValueError("cannot write trace exports into evidence")
    dest.mkdir(parents=True, mode=0o700, exist_ok=False)
    write_json(dest / "summary.json", summary)
    with (dest / "trace.jsonl").open("w", encoding="utf8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    data = json.dumps(
        dict(summary=summary, rows=rows, comparisons=comparisons or {}), ensure_ascii=False
    )
    for c in "<>&":
        data = data.replace(c, f"\\u{ord(c):04x}")
    html = Path(__file__).with_name("trace_viewer.html").read_text(encoding="utf8")
    (dest / "report.html").write_text(html.replace("__TRACE_DATA__", data), encoding="utf8")
    return dest, summary
