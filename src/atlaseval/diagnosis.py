"""Explain recorded outcomes without executing agents, graders, or submitted code."""

import json
from collections import Counter
from pathlib import Path
from typing import get_args

from .domain import DeliveryCode, Execution, Verdict
from .evidence import verified_grade, verified_run
from .storage import fingerprint, write_json

_GRAPH = {
    "planning": {
        "SCHEMA_INVALID",
        "JSON_SYNTAX_ERROR",
        "EMPTY_OUTPUT",
        "DUPLICATE_JSON_KEY",
        "UNORDERED_WORKSPACE_ACCESS",
        "DUPLICATE_NODE_ID",
        "DUPLICATE_NODE_TITLE",
        "DUPLICATE_EXECUTION_EDGE",
        "DUPLICATE_INPUT_SLOT",
        "DUPLICATE_OUTPUT_PORT",
        "DUPLICATE_PORT_BINDING",
        "GRAPH_CYCLE",
        "MULTIPLE_SINKS",
        "FINAL_NODE_NOT_SINK",
        "UNKNOWN_FINAL_NODE",
        "NODE_CANNOT_REACH_FINAL",
        "UNKNOWN_EDGE_NODE",
        "SELF_DEPENDENCY",
        "UNKNOWN_PROFILE",
        "UNKNOWN_PRODUCER_NODE",
        "UNKNOWN_BINDING_NODE",
        "UNKNOWN_OUTPUT_PORT",
        "PORT_TYPE_MISMATCH",
        "OUTPUT_PROTOCOL_MISMATCH",
        "PARALLEL_READ_WRITE_CONFLICT",
        "WRITE_NODE_REQUIRES_PATHS",
        "MAX_DEPTH_EXCEEDED",
        "MAX_NODES_EXCEEDED",
        "MAX_CONCURRENCY_EXCEEDED",
        "MAX_FANIN_EXCEEDED",
        "MAX_FANOUT_EXCEEDED",
        "INVALID_WORKSPACE_PATH",
    },
    "permission": {
        "READ_ONLY_WITH_WRITE_PATHS",
        "FINAL_WORKSPACE_ACCESS_DENIED",
        "GRAPH_PATH_DENIED",
        "GRAPH_TOOLS_DENIED",
        "CAPABILITY_DENIED",
        "PROFILE_CANNOT_WRITE",
        "PROFILE_NOT_ALLOWED",
        "MULTIPLE_WRITERS_FORBIDDEN",
        "READ_PATH_DENIED",
        "WORKSPACE_PATH_DENIED",
    },
    "tool": {"GRAPH_TOOL_FAILED"},
    "context": {
        "MISSING_REQUIRED_CONTEXT",
        "CONTEXT_INVALID",
        "CONTEXT_SCOPE_MISMATCH",
        "CONTEXT_DENIED",
        "CONTEXT_CORRUPT",
    },
    "delivery": {"GRAPH_WRITE_MISSING"},
    "timeout": {"DEADLINE", "GRAPH_WORKER_TIMEOUT"},
    "budget": {"BUDGET_EXHAUSTED"},
    "worker": {"TASK_EXECUTION_FAILED", "BLOCKED_DEPENDENCY"},
}
_STAGES = {code: key for key, group in _GRAPH.items() for code in group}
_TOOLS = {"file_read", "file_write", "file_edit"}
_ROLES = {"reader", "writer", "final"}
_DELIVERY_CODES = frozenset(get_args(DeliveryCode))
_LIMITS = {"tokens", "requests", "run_cost", "cost", "time"}


def _primary(g, graph):
    r = g.receipt
    if g.verdict == Verdict.PASS:
        return "passed", "PASS"
    if g.verdict == Verdict.UNKNOWN:
        return (
            ("infrastructure", "INFRASTRUCTURE")
            if r.execution == Execution.INFRA
            else ("verification", "UNKNOWN_VERDICT")
        )
    if r.execution == Execution.BUDGET:
        item = r.note.removeprefix("limit: ")
        if item in _LIMITS:
            return "budget", "LIMIT_" + item.upper()
        return "budget", "AGENT_BUDGET"
    if r.execution == Execution.TIMEOUT:
        return "timeout", "DEADLINE"
    if g.forbidden:
        return "permission", "WRITE_SCOPE"
    if graph and r.note.startswith("atlas graph: "):
        code = r.note.removeprefix("atlas graph: ")
        if code in _STAGES:
            return _STAGES[code], code
        return (
            ("worker", "GRAPH_EXECUTION")
            if r.telemetry.plan_digest
            else ("planning", "PLAN_REJECTED")
        )
    if r.execution != Execution.COMPLETED:
        return "agent", "AGENT_ERROR"
    if r.files is not None and set(g.changed) - set(r.files):
        return "delivery", "REMOVED_FILE"
    if r.service.get("duplicate_effects"):
        return "delivery", "DUPLICATE_EFFECT"
    if g.reason.startswith("candidate: "):
        return "verification", "CANDIDATE_ERROR"
    return "verification", "CHECK_FAILED"


def _events(receipt, graph):
    # Never trust generic adapter names, exception text, IDs or supplied attribution.
    events = []
    for s in receipt.trace:
        if s.kind not in {"tool", "write", "worker", "context"}:
            continue
        native = graph and s.source == "atlas-dag"
        known = _TOOLS if s.kind == "tool" else _ROLES
        if s.kind == "context":
            known = {"json_handoff", "context_delivery"}
        events.append(
            dict(
                kind=s.kind,
                name=s.name if native and s.name in known else "other",
                status=s.status,
                node=s.node_index if native else None,
                code=s.diagnostic_code if native else None,
                recovered=s.recovered if native else None,
                **(
                    {"worker_execution": s.worker_execution.model_dump(exclude_none=True)}
                    if native and s.kind == "worker" and s.worker_execution
                    else {}
                ),
                source="atlas"
                if native
                else ("reported" if s.source == "self-reported" else "trace"),
            )
        )
    return events


def inspect_grade(grade, agent):
    """The terminal signal and observations are separate. Earlier errors can be recovered."""
    r, t = grade.receipt, grade.receipt.telemetry
    graph = agent.kind == "atlas" and agent.mode == "planned_dag"
    stage, code = _primary(grade, graph)
    if agent.kind == "lab" and code == "AGENT_ERROR":
        stage, code = {
            "model request failed": ("model", "MODEL_REQUEST_FAILED"),
            "worker unavailable": ("worker", "WORKER_UNAVAILABLE"),
            "invalid worker handoff": ("context", "CONTEXT_INVALID"),
            "tool unavailable": ("tool", "TOOL_UNAVAILABLE"),
            "write unconfirmed": ("delivery", "WRITE_UNCONFIRMED"),
            "write verification failed": ("delivery", "WRITE_VERIFICATION_FAILED"),
        }.get(r.note, (stage, code))
    events = _events(r, graph)
    tools = [e for e in events if e["kind"] in {"tool", "write"}]
    failed_nodes = {
        e["node"]
        for e in events
        if e["kind"] == "worker" and e["code"] == code and e["status"] == "error"
    }
    failures = [e for e in tools if e["status"] in {"invalid", "denied", "fault", "error"}]
    unresolved = [e for e in failures if e["node"] in failed_nodes and e["recovered"] is False]
    details = []
    if code == "TASK_EXECUTION_FAILED":
        reasons = set()
        for e in events:
            if (
                e["kind"] != "worker"
                or e["code"] != code
                or e["status"] != "error"
                or e["node"] is None
            ):
                continue
            worker = e.get("worker_execution", {})
            if worker.get("closeout_issue"):
                reasons.add("CLOSEOUT_" + worker["closeout_issue"].upper())
            elif (
                worker.get("stop_reason") == "max_turns"
                and worker["turns_used"] == worker["max_turns"]
            ):
                reasons.add("WORKER_MAX_TURNS")
        details = sorted(reasons)
    elif code in {"AGENT_BUDGET", "BUDGET_EXHAUSTED"} and r.note == "atlas graph: BUDGET_EXHAUSTED":
        if any(
            e["kind"] == "worker"
            and e["code"] == "BUDGET_EXHAUSTED"
            and e["status"] == "error"
            and e["node"] is not None
            and e.get("worker_execution", {}).get("admission_rejection")
            for e in events
        ):
            details = ["WORKER_BUDGET_REJECTED"]
    elif code == "GRAPH_TOOL_FAILED":
        details = sorted(
            {
                e["code"]
                for e in unresolved
                if e["code"] and e["code"] not in {"UNKNOWN", "TOOL_ERROR"}
            }
        )
    elif code in {"CONTEXT_INVALID", "MISSING_REQUIRED_CONTEXT"}:
        details = sorted(
            {
                e["code"]
                for e in events
                if e["kind"] == "context"
                and e["status"] == "invalid"
                and e["node"] is not None
                and e["node"] in failed_nodes
                and e["recovered"] is False
                and e["code"] in _DELIVERY_CODES
            }
        )
    elif code in {"GRAPH_TOOLS_DENIED", "GRAPH_PATH_DENIED"} and t.graph_rejection:
        details = [t.graph_rejection]
    # Older graph receipts record the tool family, but omit per-call statuses.
    observed = sorted({name for name in (t.tools or []) if name in _TOOLS}) if graph else []
    return dict(
        stage=stage,
        code=code,
        details=details,
        events=events,
        graph_observation=t.graph_observation if graph else None,
        recorded_tools=observed,
        measured_tools=sum(e["status"] != "unknown" for e in tools),
        tool_events=len(tools),
        failed_tools=len(failures),
        recovered_tools=sum(e["recovered"] is True for e in failures),
        queue_wait_ms=sum(
            s.duration_ms or 0
            for s in r.trace
            if s.kind == "budget" and s.source == "gateway" and s.name == "reservation_wait"
        ),
    )


def review_facts(grade, agent):
    data = inspect_grade(grade, agent)
    issues = [
        e for e in data.pop("events") if e["status"] in {"error", "invalid", "denied", "fault"}
    ]
    return dict(**data, events=issues[:12], omitted=max(0, len(issues) - 12))


def summarize(rows):
    targets = [r for r in rows if r["code"] == "GRAPH_TOOL_FAILED"]
    traced = sum(bool(r["details"]) for r in targets)
    return dict(
        trials=len(rows),
        verdicts=dict(Counter(r["verdict"] for r in rows)),
        failures=dict(Counter(r["code"] for r in rows if r["verdict"] == "fail")),
        regressions=sum(bool(r.get("regressed_from")) for r in rows),
        graph_tool_failures=len(targets),
        localized=traced,
        diagnostic_coverage=traced / len(targets) if targets else None,
        measured_tools=sum(r["measured_tools"] for r in rows),
        tool_events=sum(r["tool_events"] for r in rows),
        failed_tools=sum(r["failed_tools"] for r in rows),
        recovered_tools=sum(r["recovered_tools"] for r in rows),
        queue_wait_ms=sum(r["queue_wait_ms"] for r in rows),
    )


def analyze(root: Path, revision: Path | None = None):
    manifest, exp, slots, digest = verified_run(root, revision)
    agents = {a.name: a for a in exp.agents}
    rows = []
    for slot in slots:
        trial = root / "trials" / slot.id
        g, sha = verified_grade(trial, slot, manifest["tasks"][slot.task], revision)
        r, t = g.receipt, g.receipt.telemetry
        rows.append(
            dict(
                **slot.model_dump(),
                grade_sha256=sha,
                verdict=g.verdict.value,
                execution=r.execution.value,
                checks_failed=sum(not v for v in g.checks.values()),
                checks=len(g.checks),
                started=t.workers_started,
                completed=t.workers_completed,
                regressed_from=None,
                **inspect_grade(g, agents[slot.agent]),
            )
        )
    if exp.study:
        bases = {(r["task"], r["repeat"]): r for r in rows if r["agent"] == exp.study.baseline}
        for row in rows:
            base = bases[row["task"], row["repeat"]]
            if (
                row["agent"] in exp.study.candidates
                and row["verdict"] == "fail"
                and base["verdict"] == "pass"
            ):
                row["regressed_from"] = base["id"]
    return dict(
        schema="atlaseval.diagnosis.v1",
        paired=exp.study is not None,
        experiment=exp.name,
        evidence_sha256=fingerprint([digest, [[r["id"], r["grade_sha256"]] for r in rows]]),
        regrade_verified=revision is not None,
        auto_apply=False,
        totals=summarize(rows),
        agents={a: summarize([r for r in rows if r["agent"] == a]) for a in agents},
        trials=rows,
    )


def publish(root: Path, revision: Path | None = None, out: Path | None = None):
    from .engine import new_id

    data = analyze(root, revision)
    dest = (out or (revision or root) / "diagnostics") / new_id()
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_json(dest / "summary.json", data)
    (dest / "report.html").write_text(html(data), encoding="utf8")
    return dest, data["totals"]


def html(data):
    payload = (
        json.dumps(data, ensure_ascii=True, allow_nan=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return (
        Path(__file__)
        .with_name("diagnosis.html")
        .read_text(encoding="utf8")
        .replace("@@DATA@@", payload)
    )
