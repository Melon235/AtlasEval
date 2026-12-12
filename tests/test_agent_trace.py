import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from typer.testing import CliRunner

from atlaseval import agent_trace, engine
from atlaseval.adapters import atlas_diagnostics as diag
from atlaseval.adapters.atlas import graph_spans
from atlaseval.cli import app
from atlaseval.config import load
from atlaseval.domain import Agent, Fault, Grade, Receipt, Slot, Span, Telemetry
from atlaseval.storage import read_json, write_json
from atlaseval.trace import atif_spans


def sample(spans, kind="command", rules=()):
    role = Agent(
        name="candidate",
        kind=kind,
        command=["test"] if kind == "command" else [],
        mode="planned_dag" if kind == "atlas" else "main_direct",
    )
    slot = Slot(id="t00001", repeat=1, task="tools01", agent=role.name)
    telemetry = (
        Telemetry(planner_attempts=1, plan_digest="0" * 64) if kind == "atlas" else Telemetry()
    )
    receipt = Receipt(
        slot=slot,
        execution="completed",
        input_digest="unused",
        duration_ms=22,
        trace=spans,
        telemetry=telemetry,
        service={"fault_rules": list(rules)},
        note="private note",
    )
    g = Grade(receipt=receipt, verdict="pass", functional="pass", checker_digest="unused")
    return agent_trace.project(g, role, "0" * 64)


@pytest.mark.parametrize("kind", ["qwen", "kimi"])
def test_atif_requires_unambiguous_typed_evidence(tmp_path, kind):
    p = tmp_path / "trajectory.json"
    calls = [
        dict(function_name="Bash", tool_call_id=i, arguments={"hidden": "secret"})
        for i in ["a", "b", "c", "d", "d", "e", "f", "g", "h", "i"]
    ]
    results = [
        dict(tool_call_id="b", extra={"exit_code": 12}),
        dict(tool_call_id="a", is_error=False),
        dict(tool_call_id="c", content="exit_code: 0"),
        dict(tool_call_id="d", is_error=True),
        dict(tool_call_id="e", exit_code=True),
        dict(tool_call_id="f", is_error=True, extra={"exit_code": 0}),
        dict(tool_call_id="g", is_error=False),
        dict(tool_call_id="g", is_error=False),
        dict(tool_call_id="h", is_error="false"),
    ]
    write_json(p, dict(steps=[{}, dict(tool_calls=calls, observation=dict(results=results))]))
    row = sample(list(atif_spans(p)), kind)
    tools = [e for e in row["events"] if e["kind"] == "tool"]
    assert [e["status"] for e in tools] == ["ok", "error"] + ["unknown"] * 8
    assert all(e["step"] == 2 and e["source"] == "atif" for e in tools)
    assert "secret" not in json.dumps(row)


def test_projection_filters_agent_controlled_fields_and_invalid_parents():
    private = "</script><img src=x onerror=alert(1)>"

    def tool(key, parent):
        return Span(
            kind="tool",
            span_id=key,
            parent=parent,
            source="self-reported",
            status="error",
            name=private,
            diagnostic_code="INVALID_ARGUMENT",
            node_index=22,
            recovered=True,
            fault_effect="transient",
            fault_at=1,
            signature=private,
            evidence=[private],
        )

    row = sample(
        [tool("a", "b"), tool("b", "a"), tool("x", "x"), tool("x", private), tool("z", "x")],
        rules=[dict(target="tool", effect="transient", at=1)],
    )
    assert private not in json.dumps(row) and "private note" not in json.dumps(row)
    assert row["faults"][0]["state"] == "missed"
    for item in row["events"][1:6]:
        assert item["source"] == "reported" and item["parent"] < item["id"]
        assert not {"effect", "code", "node", "recovered", "name"} & item.keys()
    assert row["events"][1]["unresolved_parent"] and row["events"][5]["unresolved_parent"]


def test_recovery_requires_same_observed_operation():
    def op(sig, kind, status):
        return Span(name="read", kind=kind, source="gateway", signature=sig, status=status)

    row = sample(
        [
            op("A", "tool", "error"),
            op("B", "tool", "ok"),
            op("A", "worker", "ok"),
            op("A", "tool", "fault"),
            op("A", "tool", "ok"),
            op("A", "tool", "ok"),
            op("C", "write", "error"),
        ]
    )
    _, first, other, worker, retry, last, again, write, *_ = row["events"]
    assert retry["retry_of"] == first["id"] and last["retry_of"] == retry["id"]
    assert first["recovered_by"] == retry["recovered_by"] == last["id"]
    assert all("retry_of" not in e for e in (other, worker, again))
    assert "recovered" not in write and row["verdict"] == "pass"


@pytest.mark.parametrize(
    "state,attempted,expected",
    [
        ("corrected", True, True),
        ("payload_changed", True, False),
        ("disabled", False, False),
        ("corrected", False, None),
        ("not_needed", False, None),
    ],
)
def test_graph_handoff_is_linked_to_the_right_worker(state, attempted, expected):
    p = NS(
        nodes=[NS(node_id="secret", wave_level=1, write_paths=["out"], read_paths=[])],
        final_node="other",
    )
    run = NS(nodes={"secret": NS(status="completed", reason_code=None)})
    evidence = {
        "actions": [],
        "execution": {"secret": {"json_handoff": dict(status=state, attempted=attempted)}},
    }
    events, _ = diag.capture(None, p, run, evidence, {}, {"secret": 1})
    row = sample(
        list(graph_spans(events)), "atlas", [dict(target="context", effect="fence_json", at=1)]
    )
    _, plan, worker, context, *_ = row["events"]
    assert plan["kind"] == "plan" and context["kind"] == "context" and context["node"] == 1
    assert context["parent"] == worker["id"] and context.get("recovered") is expected
    assert row["faults"][0]["event"] == context["id"] and "secret" not in json.dumps(row)
    assert diag.fenced("invalid", json.loads, 100) is None
    assert diag.fenced("{}", json.loads, 5) is None
    assert diag.fenced('{"k":1}', json.loads, 100) == '```json\n{"k":1}\n```'


def test_legacy_is_explicit_and_cannot_downgrade_sealed_run(tmp_path):
    exp = load(Path("configs/portable.yaml"))
    root = engine.execute(exp, tmp_path, allow_command=True)
    with pytest.raises(ValueError, match="offline lab"):
        from atlaseval.replay import replay

        replay(root)
    m = read_json(root / "manifest.json")
    m["schema"] = 2
    write_json(root / "manifest.json", m)
    with pytest.raises(ValueError, match="sealed"):
        agent_trace.collect(root, legacy=True)
    (root / "seal.json").unlink()
    runner = CliRunner()
    assert runner.invoke(app, ["trace", str(root)]).exit_code == 2
    dest = tmp_path / "legacy"
    result = runner.invoke(app, ["trace", str(root), "--legacy", "--out", str(dest)])
    assert result.exit_code == 0, result.output
    (folder,) = dest.iterdir()
    assert read_json(folder / "summary.json")["integrity"] == "legacy"
    assert "__TRACE_DATA__" not in (folder / "report.html").read_text()
    with pytest.raises(ValueError, match="sealed"):
        replay(root)


@pytest.mark.parametrize(
    "target,effect",
    [
        ("context", "timeout"),
        ("tool", "fence_json"),
        ("worker", "drop_context"),
        ("tool", "lost_ack"),
        ("write", "invalid_json"),
    ],
)
def test_effect_contract(target, effect):
    with pytest.raises(ValueError):
        Fault(target=target, effect=effect)
