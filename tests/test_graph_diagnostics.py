import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from atlaseval.adapters import atlas_diagnostics as diag
from atlaseval.adapters.atlas import graph_response, graph_spans
from atlaseval.domain import Agent, Slot
from atlaseval.execution import normalize
from atlaseval.ports import Request

SECRET = "hidden-input-123"


def fixtures():
    first = NS(node_id=SECRET, write_paths=[], read_paths=[SECRET], wave_level=0)
    end = NS(node_id="end", write_paths=[], read_paths=[], wave_level=1)
    plan = NS(nodes=[end, first], final_node="end")
    execution = NS(
        run_id="fixture",
        nodes={
            SECRET: NS(status="failed", reason_code="GRAPH_TOOL_FAILED"),
            "end": NS(status="blocked_dependency", reason_code="BLOCKED_DEPENDENCY"),
        },
    )
    return plan, execution


def action(call, status="failed", **changes):
    return dict(
        {
            "tool": "file_read",
            "node_id": SECRET,
            "path": SECRET,
            "status": status,
            "call_id": str(call),
            "ordinal": 0,
            "model_response_id": "r" + str(call),
        },
        **changes,
    )


def test_diagnose_same_target_resolution_and_parents(tmp_path):
    plan, execution = fixtures()
    rows = [
        action(1),
        action(2, "completed", path="different"),
        action(3, tool="file_edit"),
        action(4, "completed", tool="file_write"),
        action(5, "denied_before_execution", reason="GRAPH_SCOPE_DENIED"),
    ]
    events = diag.project(plan, execution, rows, {(SECRET, "1"): "READ_OFFSET_RANGE"}, {})
    assert SECRET not in json.dumps(events)
    agent = Agent(kind="atlas", name="tested", mode="planned_dag")
    req = Request(agent, "", tmp_path, tmp_path, 42, model="model")
    data = dict(
        mode="planned_dag",
        model=req.model,
        graph={"graph_observation": "complete"},
        observations=events,
        failure="GRAPH_TOOL_FAILED",
    )
    result = graph_response(req, tmp_path, data)
    spans = normalize(Slot(id="t00001", task="A01", agent=agent.name, repeat=1), req, result, 400)
    assert result.status == "agent_error" and result.workspace is None
    assert spans[1].name == "reader" and spans[1].diagnostic_code == "GRAPH_TOOL_FAILED"
    assert spans[2].diagnostic_code == "BLOCKED_DEPENDENCY" and spans[2].status == "unknown"
    assert spans[3].parent == spans[1].span_id == "t00001.n1"
    assert spans[3].diagnostic_code == "READ_OFFSET_RANGE" and spans[3].recovered is False
    assert spans[5].recovered is True and spans[-1].recovered is None
    assert spans[-1].status == "denied" and spans[-1].diagnostic_code == "GRAPH_SCOPE_DENIED"


def test_ambiguous_join_never_assigns_a_specific_reason():
    plan, execution = fixtures()
    event = action(9)
    gates = {diag._gate_key(event): (None, "INVALID_ARGUMENT")}
    result = diag.project(
        plan, execution, [event, event], {(SECRET, "9"): "READ_OFFSET_RANGE"}, gates
    )
    assert [e["code"] for e in result[-2:]] == ["TOOL_ERROR"] * 2
    gates[diag._gate_key(event)] = ("end", "INVALID_ARGUMENT")
    assert diag.project(plan, execution, [event], {}, gates)[-1]["code"] == "TOOL_ERROR"
    gates[diag._gate_key(event)] = (None, "INVALID_ARGUMENT")
    assert diag.project(plan, execution, [event], {}, gates)[-1]["code"] == "INVALID_ARGUMENT"


def test_failure_to_load_optional_trajectory_preserves_host_evidence(tmp_path, monkeypatch):
    def unavailable(*args):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(diag, "_decisions", unavailable)
    plan, execution = fixtures()
    evidence = {"actions": [action(1, tool=SECRET), action(2, "interrupted")]}
    events, state = diag.capture(tmp_path, plan, execution, evidence, {})
    assert state == "partial" and SECRET not in json.dumps(events)
    assert list(graph_spans(events))[-1].diagnostic_code == "INTERRUPTED"
    assert diag.capture(
        tmp_path, plan, execution, {"actions": [action(3, node_id="untrusted")]}, {}
    ) == ([], "unavailable")


@pytest.mark.parametrize(
    "tool,code", [("file_read", "READ_OFFSET_RANGE"), ("file_edit", "TOOL_ERROR")]
)
def test_projection_only_labels_a_matching_failed_call(tool, code):
    error = f'File "{SECRET}" contains 1 line but offset 2 exceeds the range.'

    async def fake(messages, options):
        return messages, options

    adapter = NS(name="test", chat=fake, stream=lambda m, o: o)
    labels = {}
    wrap = diag.ObservedWorker(adapter, SECRET, labels)
    blocks = [
        NS(type="tool_result", is_error=b, content=error, tool_use_id=str(i))
        for i, b in enumerate([False, True])
    ]
    msgs = [NS(content=blocks)]
    opts = object()
    m, o = asyncio.run(wrap.chat(msgs, opts))
    assert m is msgs and o is opts and wrap.stream(msgs, opts) is opts
    assert labels == {(SECRET, "1"): "READ_OFFSET_RANGE"}
    labels.clear()
    wrap.stream([*msgs, NS(role="user", content=[NS(type="text")])], opts)
    assert labels == {(SECRET, "1"): "READ_OFFSET_RANGE"}
    labels.clear()
    wrap.stream([*msgs, NS(role="assistant"), NS(role="user", content=[])], opts)
    assert not labels
    wrap.stream(msgs, opts)
    rows = [action(1, tool=tool), action(2, "completed", node_id="end")]
    events = diag.project(*fixtures(), rows, labels, {})
    assert events[-2]["code"] == code and events[-2]["recovered"] is False
    assert SECRET not in str(events)


def test_rejections_use_fixed_allowlist_only():
    class Rejected(ValueError):
        reason_code = "GRAPH_TOOLS_DENIED"

    assert diag.rejection(Rejected("write requires coding scope")) == "WRITER_SCOPE"
    assert diag.rejection(Rejected(SECRET)) is None


@pytest.mark.parametrize("issue", sorted(diag._DELIVERY_ISSUES))
@pytest.mark.parametrize("state", [None, "corrected", "not_needed"])
def test_delivery_failure_overrides_format_only_evidence(issue, state):
    plan, run = fixtures()
    code = (
        "MISSING_REQUIRED_CONTEXT"
        if issue in {"missing_port", "missing_output"}
        else "CONTEXT_INVALID"
    )
    run.nodes[SECRET] = NS(status="failed", reason_code=code, delivery_issue=issue)
    check = None if state is None else dict(status=state, attempted=state == "corrected")
    row = dict(json_handoff=check, delivery_issue=issue, output=SECRET)
    evidence = {"actions": [], "execution": {SECRET: row}}
    events, observation = diag.capture(None, plan, run, evidence, {})
    assert observation == "complete" and SECRET not in json.dumps(events)
    producer, blocked, context = list(graph_spans(events))
    assert producer.diagnostic_code == code and blocked.diagnostic_code == "BLOCKED_DEPENDENCY"
    assert context.parent == producer.span_id
    assert context.name == ("json_handoff" if state else "context_delivery")
    assert context.status == "invalid" and context.recovered is False
    assert context.diagnostic_code == "CONTEXT_" + issue.upper()


@pytest.mark.parametrize(
    "issue,record",
    [(SECRET, SECRET), ([], []), ("missing_port", None), ("missing_field", "invalid_json")],
)
def test_unconfirmed_context_detail_stays_unknown(issue, record):
    plan, run = fixtures()
    run.nodes[SECRET] = NS(status="failed", reason_code="CONTEXT_INVALID", delivery_issue=record)
    row = dict(delivery_issue=issue, json_handoff=dict(status="not_needed", attempted=False))
    events, observation = diag.capture(
        None, plan, run, {"actions": [], "execution": {SECRET: row}}, {}
    )
    assert observation == "partial" and events[-1]["code"] == "UNKNOWN"
    assert SECRET not in json.dumps(events)


def _turn_fixture(stop="max_turns", code="TASK_EXECUTION_FAILED"):
    plan, execution = fixtures()
    plan.nodes[1].max_turns = 8
    execution.nodes[SECRET].worker_stop_reason = stop
    execution.nodes[SECRET].reason_code = code
    info = dict(
        max_turns=8,
        turns_used=8,
        stop_reason=stop,
        phase="normal",
        closeout_enabled=False,
        raw_output=SECRET,
    )
    requests = [
        dict(turn=i, settlement="reported", stop_reason="tool_use", raw=SECRET) for i in range(1, 9)
    ]
    row = dict(status="failed", reason_code=code, worker_execution=info, requests=requests)
    return plan, execution, row


def _spans(tmp_path, plan, execution, row):
    events, _ = diag.capture(
        tmp_path, plan, execution, dict(actions=[], execution={SECRET: row}), {}
    )
    assert SECRET not in json.dumps(events)
    return list(graph_spans(events))


def test_native_turn_evidence_separates_provider_and_worker_stops(tmp_path):
    plan, execution, row = _turn_fixture()
    row["requests"].insert(0, dict(turn=1, settlement="written_off", error=SECRET))
    worker, blocked = _spans(tmp_path, plan, execution, row)
    assert blocked.worker_execution is None
    info = worker.worker_execution
    assert info.max_turns == info.turns_used == 8 and info.request_attempts == 9
    assert info.stop_reason == "max_turns" and info.provider_stop == "tool_use"
    assert info.admission_rejection is None


def test_projection_reports_only_settled_reserves_and_agreed_policy(tmp_path):
    plan, execution, row = _turn_fixture()
    planned = dict(brief=True, preferred_tokens=6144, downstream_headroom=4096)
    plan.nodes[1].reader_delivery = NS(**planned)
    row["reader_delivery"] = planned
    for req in row["requests"]:
        req["max_tokens"] = 6144
    row["requests"][0].update(settlement="written_off", max_tokens=SECRET)
    worker, _ = _spans(tmp_path, plan, execution, row)
    assert worker.worker_execution.completion_reserves == [6144] * 7
    assert worker.worker_execution.reader_brief is True
    assert worker.worker_execution.reader_preferred_tokens == 6144
    assert worker.worker_execution.reader_headroom == 4096
    row["reader_delivery"] = planned | {"brief": False}
    row["requests"][1]["max_tokens"] = True
    worker, _ = _spans(tmp_path, plan, execution, row)
    assert worker.worker_execution.reader_brief is None
    assert worker.worker_execution.completion_reserves is None


def test_fixed_identity_includes_grants_but_not_prompt_treatment():
    from atlaseval.adapters.atlas_dag import fixed_identity

    candidate = NS(model_dump=lambda **kwargs: {"nodes": ["read", "write"]})
    node = NS(
        node_id="read",
        profile_alias="reader",
        granted_capabilities=["research"],
        allowed_tools=["file_read"],
        read_paths=["input"],
        write_paths=[],
        wave_level=0,
        max_turns=6,
        system_prompt="baseline",
    )
    plan = NS(nodes=[node])
    control = fixed_identity(candidate, plan)
    node.system_prompt = "treatment"
    assert fixed_identity(candidate, plan) == control
    node.read_paths.append("second")
    assert fixed_identity(candidate, plan) != control


@pytest.mark.parametrize(
    "change",
    [
        {"stop_reason": "success"},
        {"stop_reason": SECRET},
        {"max_turns": 9},
        {"phase": SECRET},
        {"turns_used": True},
        {"turns_used": 7},
        {"closeout_issue": SECRET},
    ],
)
def test_unconfirmed_or_malformed_turn_receipt_preserves_original_code(tmp_path, change):
    plan, execution, row = _turn_fixture()
    row["worker_execution"].update(change)
    worker, _ = _spans(tmp_path, plan, execution, row)
    assert worker.worker_execution is None and worker.diagnostic_code == "TASK_EXECUTION_FAILED"


def test_rejection_is_local_to_the_failed_request_and_only_exports_verified_counts(tmp_path):
    plan, execution, row = _turn_fixture("provider_unavailable", "BUDGET_EXHAUSTED")
    numbers = dict(
        remaining_tokens=16555,
        raw_prompt_estimate=14729,
        scaled_prompt_estimate=16939,
        completion_reserve=4096,
        estimated_tokens=21035,
        used_tokens=83445,
        reserved_tokens=0,
        written_off_tokens=0,
        worker=SECRET,
    )
    last = row["requests"][-1]
    last.update(settlement="rejected", reason_code="BUDGET_EXHAUSTED", admission_rejection=numbers)
    worker, _ = _spans(tmp_path, plan, execution, row)
    info = worker.worker_execution
    assert info.provider_stop is None
    assert info.admission_rejection.estimated_tokens == 21035
    assert info.admission_rejection.remaining_tokens == 16555
    for corrupt in [
        {"estimated_tokens": 9},
        {"remaining_tokens": True},
        {"reserved_tokens": -1},
        {"scaled_prompt_estimate": SECRET},
    ]:
        last["admission_rejection"] = numbers | corrupt
        worker, _ = _spans(tmp_path, plan, execution, row)
        assert worker.worker_execution.admission_rejection is None
    last.update(settlement="reported", admission_rejection=numbers)
    worker, _ = _spans(tmp_path, plan, execution, row)
    assert worker.worker_execution.admission_rejection is None
