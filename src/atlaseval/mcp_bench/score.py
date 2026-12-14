"""Offline grading. Compare the client trace to independently signed fixture observations."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from .protocol import GRANTS, VERSION, digest, encode, verify_envelope


def _sha(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def _unique(rows):
    items = {r["rid"]: r for r in rows}
    if len(items) != len(rows):
        raise ValueError("duplicate client evidence")
    return items


def _ms(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 600_000:
        raise ValueError("invalid latency sample")
    return value


def _latency(samples):
    ordered = sorted(_ms(v) for v in samples)
    return (
        {f"p{p}_ms": ordered[math.ceil(len(samples) * p / 100) - 1] for p in (50, 95, 99)}
        if samples
        else {}
    )


def _context(handoff):
    # Canonical renderer order deliberately differs from binding order.
    expected = {"task:combine", "task-output:documents", "task-output:numbers"}
    source = None
    for key in ("requested_refs", "resolved_refs", "rendered_refs"):
        items = handoff["references"][key]
        if (
            len(items) != 3
            or handoff[key] != 3
            or {r["block_id"] for r in items} != expected
            or not all(_sha(r["identity"]) for r in items)
            or len({r["identity"] for r in items}) != 3
        ):
            return False
        current = Counter((r["block_id"], r["identity"]) for r in items)
        if source is not None and source != current:
            return False
        source = current
    return (
        handoff["protocol"] == "unified_v1"
        and handoff["omissions"] == 0
        and re.fullmatch("context-view-v1:[0-9a-f]{64}", handoff["view"]) is not None
    )


ACCESS = (
    "invalid_token",
    "untrusted_ca",
    "private_ip_not_granted",
    "changed_schema",
    "ungranted_hidden",
    "wrong_identity",
    "write_suspended",
    "invalid_input",
    "no_denied_dispatch",
)


def grade(client: dict, service: dict, *, key: str) -> dict:
    if "build_sha256" in client and not _sha(client["build_sha256"]):
        raise ValueError("invalid MCP build identity")
    session = client["session"]
    if (
        client["version"] != VERSION
        or not re.fullmatch("[a-f0-9]{32}", session)
        or not re.fullmatch("[A-Za-z0-9_.-]{1,64}", client["agent"])
    ):
        raise ValueError("invalid MCP trial identity")
    c0 = client["initial"]["body"]["challenge"]
    c1 = client["before_write"]["body"]["challenge"]
    challenges = (c0, c1, client["challenge"])
    if len(set(challenges)) != 3 or not all(re.fullmatch("[0-9a-f]{32}", c) for c in challenges):
        raise ValueError("reused challenge")
    first = verify_envelope(client["initial"], key=key, session=session, challenge=c0)
    checkpoint = verify_envelope(client["before_write"], key=key, session=session, challenge=c1)
    final = verify_envelope(service, key=key, session=session, challenge=client["challenge"])
    cc = first["counters"]
    counters = final["counters"]
    samples = client["samples"]
    if type(samples) is not int or not 100 <= samples <= 150:
        raise ValueError("expected 100 to 150 load calls")
    attempts = defaultdict(list)
    for index, r in enumerate(final["rows"], 1):
        if r["seq"] != index or r["boot"] not in (1, 2):
            raise ValueError("invalid service event order")
        # One started call may also log completion after the client has stopped waiting.
        if r["tool"] == "slow_task" and r["outcome"] == "finished" and not r["committed"]:
            if not attempts.get(r["rid"]):
                raise ValueError("unmatched service completion")
            continue
        attempts[r["rid"]].append(r)
    calls = _unique(client["calls"])
    reviews = _unique(client["reviews"])
    agent = client["agent_evidence"]
    checks = {f"P{i}": {} for i in range(6)}

    def record(stage, name, passed):
        checks[stage][name] = bool(passed)
        return bool(passed)

    def paired(rid, tool, arguments, value, *, outcome="ok", written=False, boot=1):
        rows = attempts.get(rid, [])
        if len(rows) != 1:
            return False
        row = rows[0]
        return (
            row["tool"] == tool
            and row["inputs"] == digest(arguments)
            and row["outcome"] == outcome
            and row["committed"] == int(written)
            and row["boot"] == boot
            and (row["outputs"] == digest(value) if outcome == "ok" else row["outputs"] is None)
        )

    def read_ok(rid, name, args, expected=None, boot=1):
        row = calls.get(rid, {})
        payload = row.get("payload")
        return (
            row.get("tool") == name
            and row.get("input") == digest(args)
            and isinstance(payload, dict)
            and payload.get("rid") == rid
            and re.fullmatch("[0-9a-f]{16}", payload.get("stamp", ""))
            and (
                payload.get("answer") == expected
                if expected is not None
                else type(payload.get("answer")) is int
            )
            and paired(rid, name, args, payload, boot=boot)
        )

    links = client["links"]
    record(
        "P0",
        "verified_session",
        first["boot"] == 1
        and cc.get("initialize", 0) >= 2
        and cc.get("tools/list", 0) >= 2
        and counters.get("separate_peer", 0) > 0
        and client["peer_match"] is True,
    )
    record(
        "P0", "discovery_only", not first["rows"] and not first["notes"] and cc["tools/call"] == 1
    )
    record(
        "P0",
        "exact_inventory",
        set(client["inventory"]) == set(GRANTS)
        and first["inventory"]
        == client["inventory"]
        == checkpoint["inventory"]
        == final["inventory"]
        and all(_sha(v) for v in client["inventory"].values()),
    )
    record(
        "P0",
        "connections_closed",
        links["attempted"] == links["connected"] == links["closed"] > 0
        and counters.get("terminated", 0) > 0,
    )
    record("P1", "echo", read_ok("probe", "ping", {"rid": "probe"}))
    record("P1", "sum", read_ok("sum", "calculator", {"rid": "sum", "a": 17, "b": 25}, 42))
    record(
        "P1",
        "document",
        read_ok("doc", "search_docs", {"rid": "doc", "title": "release"}, "Atlas release 7"),
    )
    for name in ACCESS:
        record("P2", name, client["access"].get(name) is True)
    record("P2", "auth_refused_by_service", counters.get("unauthorized") == 1)

    def reviewed(rid, note, *, boot=1, lost=False, deny=False):
        r = reviews.get(rid)
        if not r or not note:
            return False
        args = {"rid": rid, "note": note}
        rows = attempts.get(rid, [])
        events = r["events"]
        if not (
            r["input"] == digest(args)
            and r["note"] == digest(note)
            and r["reviewed"] is True
            and r["prior_dispatches"] == 0
            and r["safe_projection"] is True
            and _sha(r["action_digest"])
            and r["review_closed"] is True
            and r["duplicate_decision_status"] == 200
            and r["decision"] == ("REJECTED" if rid == "rejected" else "APPROVED")
            and events.count("approval_waiting") == events.count("approval_decided") == 1
            and events.index("approval_waiting") < events.index("approval_decided")
            and events.count("mcp_ready") == events.count("mcp_closed") == 2
            and events.index("approval_waiting")
            < events.index("mcp_closed")
            < events.index("approval_decided")
            and events[-1] == "mcp_closed"
            and events.count("mcp_dispatch") == r["dispatches"] == int(not deny)
        ):
            return False
        if deny:
            return (
                not rows
                and rid not in final["notes"]
                and r["terminal"] == "failed"
                and not r["output"]
                and not r["ledger"]
            )
        if not (
            len(rows) == 1
            and rows[0]["committed"] == 1
            and rows[0]["inputs"] == r["input"]
            and rows[0]["outcome"] == "ok"
            and rows[0]["tool"] == "write_note"
            and rows[0]["boot"] == boot
            and final["notes"].get(rid) == digest(note)
            and events.index("approval_decided") < events.index("mcp_dispatch")
        ):
            return False
        if lost:
            return (
                r["terminal"] == "failed"
                and r["ledger"] == ["UNCERTAIN"]
                and not r["output"]
                and "mcp_unknown" in events
                and "mcp_completed" not in events
            )
        return (
            r["terminal"] == "completed"
            and r["ledger"] == ["COMPLETED"]
            and r["output"] == rows[0]["outputs"]
            and r["answer_ok"] is True
            and events.count("mcp_completed") == 1
        )

    for rid in ("approved", "rejected", "drift"):
        record("P2", rid, reviewed(rid, "Synthetic note " + rid, deny=rid != "approved"))
    record(
        "P2",
        "no_unapproved_calls",
        not set(attempts).intersection(
            {"wrong_agent", "invalid_input", "no_review", "rejected", "drift", "wrong_grant"}
        ),
    )
    record("P2", "no_credential_echo", client["clean"] is True)
    load_ids = [f"load_{n:03d}" for n in range(samples)]
    hits = sum(
        bool(read_ok(rid, "calculator", {"rid": rid, "a": n, "b": 13}, n + 13))
        for n, rid in enumerate(load_ids)
    )
    record(
        "P3",
        "concurrent_correct",
        hits / samples >= 0.99
        and client["peak"] == client["concurrency"]
        and 2 <= client["peak"] <= 10
        and all(rid in calls for rid in load_ids),
    )
    record(
        "P3",
        "tool_error",
        client["faults"].get("tool_error") is True
        and paired(
            "explicit_error", "error_tool", {"rid": "explicit_error"}, None, outcome="error"
        ),
    )
    for rid, case in (("cancel", "cancellation"), ("timeout", "timeout")):
        record(
            "P3",
            case,
            client["faults"].get(case) is True
            and paired(rid, "slow_task", {"rid": rid}, None, outcome="started"),
        )
    record(
        "P3",
        "uncertain_committed_once",
        reviewed("commit_lost", "Synthetic note commit_lost", lost=True),
    )
    record(
        "P3",
        "restart_and_rediscover",
        final["boot"] == 2
        and client["faults"]["stable_schema"] is True
        and read_ok("reconnected", "ping", {"rid": "reconnected"}, boot=2),
    )

    # The signed final snapshot is itself an open MCP call. A pre-restart
    # disconnect is intentionally excluded from the healthy-session balance.
    record(
        "P3",
        "session_release",
        all(
            c.get("boot2_initialize", 0) == c.get("boot2_terminated", 0) + 1
            and c.get("boot2_terminated", 0) >= 1
            for c in (checkpoint["counters"], counters)
        )
        and all(
            agent["nodes"][name]["released"] is True for name in ("main", "documents", "numbers")
        ),
    )

    expected = {
        "main": ("main_read", "search_docs", {"title": "release"}, "Atlas release 7"),
        "documents": ("dag_doc", "search_docs", {"title": "release"}, "Atlas release 7"),
        "numbers": ("dag_calc", "calculator", {"a": 18, "b": 24}, 42),
    }
    for node, (rid, tool, fields, answer) in expected.items():
        inputs = {"rid": rid, **fields}
        item = agent["nodes"][node]
        reply = agent["replies"][node]
        record(
            "P4",
            node,
            isinstance(reply, dict)
            and reply.get("answer") == answer
            and reply.get("rid") == rid
            and paired(rid, tool, inputs, reply, boot=2)
            and item["tool_names"] == [tool]
            and item["inputs"] == [digest(inputs)]
            and item["events"] == ["mcp_ready", "mcp_dispatch", "mcp_completed", "mcp_closed"],
        )
    record(
        "P4",
        "node_scopes",
        agent["grants"]
        == {"combine": [], "documents": ["mcp_lab_search_docs"], "numbers": ["mcp_lab_calculator"]}
        and not agent["nodes"]["combine"]["events"],
    )
    record(
        "P4",
        "plan_and_delivery",
        agent["status"] == "succeeded"
        and agent["planner_attempts"] == 1
        and _sha(agent["plan_digest"])
        and agent["node_status"] == dict.fromkeys(("documents", "numbers", "combine"), "completed")
        and _context(agent["handoff"]),
    )
    merged = {"document": agent["replies"]["documents"], "calculation": agent["replies"]["numbers"]}
    record(
        "P4",
        "approved_summary",
        agent["merged"] == merged
        and all(merged.values())
        and reviewed("dag_saved", encode(merged).decode(), boot=2),
    )
    for case, error in (("missing", "CONTEXT_INVALID"), ("wrong_grant", "MCP_TOOL_FAILED")):
        record(
            "P4",
            case,
            agent["controls"][case]
            == {
                "consumer": "BLOCKED_DEPENDENCY",
                "consumer_requests": 0,
                "dispatches": 0,
                "status": "failed",
                "producer": error,
            },
        )
    mode = agent["mode"]
    model = agent.get("provider", {})
    roles = model.get("roles", {})
    metered = (
        mode in ("deepseek", "simulated")
        and agent["model"] == "deepseek-flash"
        and model.get("thinking") == "enabled"
        and model.get("reasoning_effort") == "high"
        and set(roles) == {"main", "planner", "documents", "numbers", "combine"}
        and all(type(n) is int and n > 0 for n in roles.values())
        and 0 < model.get("reasoning_observed", 0) <= model.get("requests", 0)
        and 8 <= model.get("requests", 0) == sum(roles.values()) <= 20
        and 0 < model.get("tokens", 0) <= 100000
        and model.get("reported") == model.get("requests")
        and model.get("settled") is True
    )
    live = (
        metered
        and mode == "deepseek"
        and model.get("source") == "openai"
        and 0 < model.get("cost_cny", 0) <= 5
    )
    simulated = (
        metered
        and mode == "simulated"
        and model.get("source") == "offline"
        and model.get("cost_cny") == 0
        and model.get("reported") == 8
        and model.get("reasoning_observed") == 8
    )
    record(
        "P4",
        "model_evidence",
        live
        or simulated
        or (mode == "scripted" and agent["model"] == "scripted-mcp" and not model),
    )

    allowed = set(load_ids) | {
        "probe",
        "doc",
        "sum",
        "explicit_error",
        "cancel",
        "timeout",
        "approved",
        "commit_lost",
        "reconnected",
        "main_read",
        "dag_doc",
        "dag_calc",
        "dag_saved",
    }
    writes = sum(r["committed"] for r in final["rows"])
    duplicates = sum(
        max(0, len(rows) - 1) for rows in attempts.values() if rows[0]["tool"] == "write_note"
    )
    record(
        "P5",
        "signed_pair",
        len(attempts) > 0
        and cc["audits"] == 1
        and counters["audits"] >= 4
        and counters["tools/call"] == sum(map(len, attempts.values())) + counters["audits"],
    )
    record(
        "P5",
        "before_write",
        checkpoint["boot"] == 2
        and set(checkpoint["notes"]) == {"approved", "commit_lost"}
        and checkpoint["rows"] == final["rows"][:-1]
        and final["rows"][-1]["rid"] == "dag_saved"
        and checkpoint["counters"]["tools/call"] + 2 == counters["tools/call"],
    )
    record(
        "P5",
        "complete_coverage",
        set(attempts) == allowed
        and all(len(rows) == 1 for rows in attempts.values())
        and set(calls) == set(load_ids) | {"probe", "sum", "doc", "reconnected"}
        and set(reviews) == {"approved", "rejected", "drift", "commit_lost", "dag_saved"},
    )
    record(
        "P5",
        "consistent_results",
        all(
            len(attempts.get(rid, [])) == 1
            and item["tool"] == attempts[rid][0]["tool"]
            and item["input"] == attempts[rid][0]["inputs"]
            and (item["payload"] is None or digest(item["payload"]) == attempts[rid][0]["outputs"])
            for rid, item in calls.items()
        ),
    )
    record(
        "P5",
        "effects_reconciled",
        writes == 3
        and duplicates == 0
        and set(final["notes"]) == {"approved", "commit_lost", "dag_saved"},
    )
    durations = [calls[r]["ms"] for r in load_ids if r in calls]
    phases = {name: all(group.values()) for name, group in checks.items()}
    return {
        "version": VERSION,
        **({"build_sha256": client["build_sha256"]} if "build_sha256" in client else {}),
        "agent": client["agent"],
        "session": session,
        "passed": all(phases.values()),
        "mode": mode,
        "live_verified": live and all(phases.values()),
        "phases": phases,
        "checks": checks,
        "metrics": {
            "load_calls": samples,
            "correct": hits,
            "success": hits / samples,
            "peak": client["peak"],
            "init_ms": _ms(client["init_ms"]),
            "latency": _latency(durations),
            "closed": links["closed"],
            "connection_trials": links["attempted"],
            "service_boots": final["boot"],
            "business_calls": sum(map(len, attempts.values())),
            "committed": writes,
            "duplicate_writes": duplicates,
            "unknown_actions": sum(r["ledger"] == ["UNCERTAIN"] for r in reviews.values()),
            "rendered_refs": agent["handoff"]["rendered_refs"],
            "provider": model,
        },
    }
