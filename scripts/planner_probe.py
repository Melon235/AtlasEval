"""Exercise the pinned Atlas validator and repair budget with offline provider replies.

No input in this probe can reach execution. The second proposal deliberately
violates a permission rule so that no sandbox service is needed.
"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from atlaseval import gateway
from atlaseval.adapters import atlas
from atlaseval.adapters.atlas_dag import READ_ONLY_HINT, WRITER_HINT_SHA256, WRITER_READ_HINT
from atlaseval.config import load
from atlaseval.domain import Execution
from atlaseval.ports import Request
from atlaseval.tasks import prepare

REPAIRABLE = {
    "schema": "SCHEMA_INVALID",
    "syntax": "JSON_SYNTAX_ERROR",
    "duplicate": "DUPLICATE_JSON_KEY",
    "blank": "EMPTY_OUTPUT",
}


def reply(model, case):
    node = dict(node_id="write", objective="Update", profile_alias="coding_worker", title="Update")
    if case == "schema":
        node["private_unexpected_field"] = "do_not_export"
    elif case == "missing_read":
        node["workspace_intent"] = dict(mode="write_paths", paths=["windows.py"])
    else:
        node["workspace_intent"] = dict(mode="read_only", paths=["windows.py"])
    proposal = dict(
        nodes=[
            node,
            dict(node_id="end", objective="End", profile_alias="general_worker", title="End"),
        ],
        execution_edges=[dict(source_node="write", target_node="end")],
        final_node="end",
    )
    text = {
        "blank": "  ",
        "syntax": '{"nodes": [',
        "duplicate": '{"nodes": [], "nodes": []}',
    }.get(case, json.dumps(proposal))
    msg = dict(role="assistant", content=text)
    return 200, json.dumps(
        dict(
            id="fake",
            object="chat.completion",
            model=model,
            created=1,
            choices=[dict(index=0, message=msg, finish_reason="stop")],
            usage=dict(prompt_tokens=1200, completion_tokens=200, total_tokens=1400),
        )
    ).encode()


def probe(config, agent, case):
    issue = REPAIRABLE.get(case)
    cfg = config.gateway.model_copy(
        update={"provider": "offline", "token_estimator": "bytes", "bind": "127.0.0.1"}
    )
    calls = []

    def mock(body):
        system = body["messages"][0]["content"]
        calls.append((system.count(READ_ONLY_HINT), system.count(WRITER_READ_HINT)))
        return reply(body["model"], case if len(calls) == 1 else "permission")

    ledger = gateway.Ledger(cfg)
    with (
        TemporaryDirectory() as tmp,
        patch.object(gateway, "mock_completion", mock),
        gateway.serve(gateway.Meter(ledger, agent, config.model, 60)) as meter,
    ):
        root = Path(tmp)
        workspace = root / "seed"
        task = prepare("H01", workspace)
        result = atlas.run(
            Request(
                agent,
                task.prompt,
                workspace,
                root,
                60,
                config.model,
                base_url=meter.url,
                token=meter.key,
                write_paths=tuple(task.allowed),
            )
        )
        t = result.telemetry
        expected = 1 + int(issue is not None and agent.options.get("planner_repairs", 0))
        expect_hint = agent.options.get("read_only_hint", False)
        writer = agent.options.get("writer_read_hint", False)
        assert t.writer_read_hint_sent is writer
        assert t.writer_read_hint_sha256 == (WRITER_HINT_SHA256 if writer else None)
        assert result.status == Execution.ERROR and not result.workspace and not t.plan_digest
        assert (
            calls == [(int(expect_hint), int(writer))] * expected
            and expected == t.planner_attempts == meter.counts["model"]
        )
        assert t.planner_hint_sent == expect_hint and meter.tokens == 1400 * expected
        assert t.first_plan_error == issue
        assert case != "schema" or t.first_plan_error_fields == ["nodes.[].?"]
        assert "private_unexpected_field" not in str(t) and "do_not_export" not in str(t)
        if issue and expected == 1:
            assert result.note.endswith(issue) and t.plan_schema_valid is False
            assert t.writer_targets_without_read is None
        elif case == "missing_read":
            assert result.note.endswith("GRAPH_PATH_DENIED") and t.plan_schema_valid is True
            assert t.writer_targets_without_read == t.writer_target_count == 1
        else:
            assert t.plan_schema_valid is True
            assert t.writer_targets_without_read == 0
            assert result.note.endswith("READ_ONLY_WITH_WRITE_PATHS")
            assert "nodes.[].workspace_intent.paths" in t.plan_error_fields
        print(agent.name, case, expected, result.note, flush=True)


if __name__ == "__main__":
    os.environ.pop("DEEPSEEK_API_KEY", None)
    os.environ.pop("OPEN_SANDBOX_API_KEY", None)
    os.environ["OPEN_SANDBOX_ENDPOINT"] = "127.0.0.1:1"
    exp = load(Path(__file__).resolve().parents[1] / "configs/planner.yaml")
    writer = exp.agents[3].model_copy(
        update={"name": "writer", "options": {"read_only_hint": True, "writer_read_hint": True}}
    )
    for a in [*exp.agents, writer]:
        if a.mode == "planned_dag":
            for case in (*REPAIRABLE, "permission", "missing_read"):
                probe(exp, a, case)
