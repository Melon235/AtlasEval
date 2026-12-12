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
    rows = [action(1, tool=tool), action(2, "completed", node_id="end")]
    events = diag.project(*fixtures(), rows, labels, {})
    assert events[-2]["code"] == code and events[-2]["recovered"] is False
    assert SECRET not in str(events)


def test_rejections_use_fixed_allowlist_only():
    class Rejected(ValueError):
        reason_code = "GRAPH_TOOLS_DENIED"

    assert diag.rejection(Rejected("write requires coding scope")) == "WRITER_SCOPE"
    assert diag.rejection(Rejected(SECRET)) is None
