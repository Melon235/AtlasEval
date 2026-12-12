import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlaseval import gateway
from atlaseval.adapters.atlas import graph_response
from atlaseval.adapters.atlas_dag import export_seal, pinned_seed
from atlaseval.config import load
from atlaseval.domain import Execution
from atlaseval.engine import plan
from atlaseval.ports import InfrastructureError
from atlaseval.thinking import ToolHistory, adapt_plan_schema


def test_thinking_matrix():
    exp = load(Path("configs/thinking.yaml"))
    assert len(plan(exp)) == 9 and exp.gateway.thinking == "enabled"
    assert exp.agents[0].mode == "planned_dag"
    assert len({a.limits for a in exp.agents}) == 1
    for name in ("kimi", "atlas-offline"):
        with pytest.raises(ValueError, match="planned_dag"):
            exp.__class__.model_validate(
                {**exp.model_dump(), "agents": [dict(name="bad", kind=name, mode="planned_dag")]}
            )


def test_relay_parallel_tools_and_collision():
    history = ToolHistory()
    calls = [{"id": "first"}, {"id": "second"}]

    def message(value):
        return {"choices": [{"message": {"tool_calls": calls, "reasoning_content": value}}]}

    assert history.observe([message("opaque")])
    turn = {"role": "assistant", "tool_calls": calls}
    assert not history.restore([{**turn, "tool_calls": calls[::-1]}])
    assert not history.restore([{**turn, "reasoning_content": "provided"}])
    assert history.restore([turn]) == 1 and turn.pop("reasoning_content") == "opaque"
    history.observe([message("different")])
    assert not history.restore([turn])


def test_thinking_meter_usage_replay_and_privacy(monkeypatch):
    exp = load(Path("configs/thinking.yaml"))
    cfg = exp.gateway.model_copy(
        update={"provider": "offline", "token_estimator": "bytes", "bind": "127.0.0.1"}
    )
    m = gateway.Meter(gateway.Ledger(cfg), exp.agents[1], exp.model, 30)

    def mock(body):
        assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "high"
        assert "temperature" not in body and "top_p" not in body
        usage = {
            "prompt_tokens": 42,
            "completion_tokens": 13,
            "completion_tokens_details": {"reasoning_tokens": 7},
        }
        if body.get("stream"):
            deltas = [
                {"reasoning_content": "private-"},
                {"reasoning_content": "mock"},
                {"tool_calls": [{"index": 0, "id": "pair"}]},
            ]
            rows = [{"choices": [{"delta": d}]} for d in deltas] + [{"usage": usage}]
            return 200, (
                "".join("data: " + json.dumps(r) + "\n\n" for r in rows) + "data: [DONE]\n"
            ).encode()
        assert body["messages"][0]["reasoning_content"] == "private-mock"
        return 200, json.dumps({"usage": usage, "choices": []}).encode()

    monkeypatch.setattr(gateway, "mock_completion", mock)
    with gateway.serve(m):
        m.chat(
            {
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
                "temperature": 1,
                "top_p": 0.5,
            }
        )
        m.chat({"messages": [{"role": "assistant", "tool_calls": [{"id": "pair"}]}]})
        assert m.trace[1].reasoning_tokens == 7 and m.trace[1].history_restored == 1
        assert m.trace[0].reasoning_observed is True
        assert m.tokens == 110 and "private-mock" not in str(m.trace)
    assert not m.history.turns


def test_json_mode_preserves_plan_contract():
    body = {
        "messages": [{"role": "system", "content": "rules"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"schema": {"required": ["final_node"]}},
        },
    }
    adapt_plan_schema(body)
    assert body["response_format"] == {"type": "json_object"}
    assert "final_node" in body["messages"][0]["content"] and body["messages"][0][
        "content"
    ].startswith("rules")


def test_planned_staging_only_sealed_outputs(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "seed").write_text("unchanged")
    name = "out/target"
    commit, names = pinned_seed(source, tmp_path / "repo", [name])
    assert len(commit) == 40 and set(names) == {"seed", name}
    assert not (source / name).exists()
    root = tmp_path / "candidate"
    (root / "out").mkdir(parents=True)
    (root / name).write_text("candidate")
    digest = "sha256:" + hashlib.sha256(b"candidate").hexdigest()
    seal = SimpleNamespace(changed_paths=[name], candidate_root=root, file_digests=[(name, digest)])
    export_seal(source, tmp_path / "result", seal, [name])
    assert (tmp_path / "result" / name).read_text() == "candidate"
    assert not (tmp_path / "result/.git").exists()
    with pytest.raises(ValueError, match="granted"):
        export_seal(source, tmp_path / "outside", seal, [])
    (root / name).write_text("changed")
    with pytest.raises(ValueError, match="mismatch"):
        export_seal(source, tmp_path / "bad", seal, [name])


def test_graph_failure_does_not_claim_success(tmp_path):
    req = SimpleNamespace(model="flash")
    data = {"mode": "planned_dag", "model": "flash", "graph": {}, "failure": "SCHEMA_INVALID"}
    assert graph_response(req, tmp_path, data).status == Execution.ERROR
    with pytest.raises(InfrastructureError):
        graph_response(req, tmp_path, {**data, "status": "COMPLETED"})


def test_graph_diagnostics_never_echo_model_defined_properties():
    from atlaseval.adapters.atlas_dag import safe_fields

    unknown = ("nodes", 3, "sensitive_generated_property")
    fields = safe_fields([unknown, "nodes[0].workspace_intent.paths", unknown])
    assert fields == ["nodes.[].?", "nodes.[].workspace_intent.paths"]
    assert safe_fields(fields) == fields
    assert "sensitive" not in str(fields)
