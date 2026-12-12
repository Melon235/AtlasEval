import json
from pathlib import Path

import pytest

from atlaseval.adapters import atlas, harbor
from atlaseval.domain import Agent
from atlaseval.metrics import context_summary
from atlaseval.ports import InfrastructureError, Request
from atlaseval.storage import write_json


def request(tmp_path, agent):
    seed = tmp_path / "input" / "workspace"
    seed.mkdir(parents=True)
    (seed / "data").write_text("initial")
    return Request(
        Agent(kind=agent, name="demo"), "read and update", seed, tmp_path, 30, "deepseek-chat"
    )


@pytest.mark.parametrize("kind", ["qwen", "kimi"])
def test_harbor_adapter_uses_exported_workspace(kind, monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-test-placeholder")

    def invoke(args, cwd, timeout, env, *, terminate_grace):
        assert terminate_grace == 30
        assert args[args.index("--agent") + 1] == {"qwen": "qwen-coder", "kimi": "kimi-code"}[kind]
        assert args[args.index("--model") + 1] == "deepseek/deepseek-chat"
        assert "unit-test-placeholder" not in str(args)
        assert ("OPENAI_API_KEY" if kind == "qwen" else "KIMI_MODEL_API_KEY") in env
        task = cwd / "atlas-task"
        assert (task / "environment/seed/data").read_text() == "initial"
        assert not (task / "tests").exists()
        trial = cwd / "jobs/trial/task__one"
        write_json(
            trial / "result.json",
            {
                "agent_info": {
                    "name": harbor.AGENTS[kind],
                    "version": "test",
                    "model_info": {"name": "deepseek-chat"},
                },
                "agent_result": {"n_input_tokens": 12, "n_output_tokens": 3},
            },
        )
        write_json(
            trial / "agent/trajectory.json",
            {"steps": [{"tool_calls": [{"function_name": "read"}]}]},
        )
        write_json(trial / "artifacts/app/data", 42)
        return 0, b""

    monkeypatch.setattr(harbor, "invoke", invoke)
    res = harbor.run(request(tmp_path, kind))
    assert (res.workspace / "data").read_text().strip() == "42"
    assert res.telemetry.tokens == 15 and res.telemetry.tools == ["read"]


def test_harbor_partial_usage_is_unknown(tmp_path):
    m = harbor.project({"agent_result": {"n_input_tokens": 32}}, tmp_path / "missing")
    assert m.tokens is None and m.tool_calls is None and m.cost_usd is None


def test_atlas_sandbox_probe_projection():
    probes = {"host_only_visible": False, "sandbox_only_visible_on_host": False}
    data = {
        "sandbox": {
            "provider": "opensandbox",
            "network_probe": "PASS",
            "host_separation": probes,
            "destroyed": True,
        }
    }
    assert atlas.project(data).sandbox_host_separation is None
    probes["sandbox_only_read_back"] = True
    info = atlas.project(data)
    assert info.sandbox_host_separation and info.sandbox_destroyed
    assert info.sandbox_network_probe == "PASS" and info.sandbox_provider == "opensandbox"
    probes["host_only_visible"] = True
    assert atlas.project(data).sandbox_host_separation is False


def test_live_atlas_reads_sandbox_export_not_host_seed(tmp_path, monkeypatch):
    req = request(tmp_path, "atlas")

    def fake(argv, cwd, timeout, env):
        assert "--no-sandbox" not in argv
        assert env["ATLASOS_WORKSPACE_ROOTS"] == str(req.workspace.parent)
        root = Path(argv[argv.index("--runs-root") + 1]) / "app-1"
        write_json(root / "workspace/file", 1)
        goal = root / "goal-app-1"
        write_json(goal / "workspace/file", 2)
        write_json(
            goal / "session.json",
            {
                "status": "succeeded",
                "provider": "deepseek",
                "delegation_enabled": False,
                "isolation": "sandbox",
                "model": "deepseek-chat",
                "metrics": {"system_total_tokens": 50},
            },
        )
        return 0, json.dumps({"run_id": "app-1", "status": "COMPLETED"}).encode()

    monkeypatch.setattr(atlas, "invoke", fake)
    res = atlas.run(req)
    assert (res.workspace / "file").read_text().strip() == "2"
    assert res.telemetry.tokens == 50


def test_missing_receipt_cannot_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(atlas, "invoke", lambda *_: (0, b"{}"))
    with pytest.raises(InfrastructureError):
        atlas.run(request(tmp_path, "atlas"))


def test_context_delivery_keeps_unknown():
    ref = {"scope": "x", "stages": {"rendered": {"state": "yes"}}}
    data = {"run_id": "x", "mode": "planned_dag", "context": [ref]}
    stages = context_summary(data)["x"]["stages"]
    assert stages["rendered"]["yes"] == 1 and stages["sdk_delivered"]["unknown"] == 1
    ref["scope"] = "y"
    with pytest.raises(ValueError):
        context_summary(data)
