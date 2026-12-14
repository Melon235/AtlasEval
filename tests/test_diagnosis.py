"""A diagnosis can only narrow a failure when the sealed evidence supports it."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval import diagnosis, engine, review, study
from atlaseval.cli import app
from atlaseval.config import load
from atlaseval.domain import Agent, Experiment, Grade, Receipt, Slot, Span, Telemetry
from atlaseval.storage import read_json, write_json

ATLAS = Agent(name="dag", kind="atlas", mode="planned_dag")
OTHER = Agent(name="external", kind="command", command=["unused"])


def grade(
    *spans,
    code="GRAPH_TOOL_FAILED",
    note=None,
    execution="agent_error",
    verdict="fail",
    telemetry=None,
):
    return Grade(
        receipt=Receipt(
            slot=Slot(id="t00001", agent="dag", task="A01", repeat=1),
            note="atlas graph: " + code if note is None else note,
            execution=execution,
            duration_ms=1,
            input_digest="in",
            trace=list(spans),
            telemetry=telemetry or Telemetry(),
        ),
        functional="unknown",
        verdict=verdict,
        checker_digest="checks",
    )


def obs(node, name="file_read", code="READ_OFFSET_RANGE", **kwargs):
    return Span(
        **dict(
            dict(
                kind="tool",
                status="error",
                name=name,
                source="atlas-dag",
                node_index=node,
                diagnostic_code=code,
                recovered=False,
            ),
            **kwargs,
        )
    )


def test_associate_only_unrecovered_tool_failures_with_the_failed_node():
    g = grade(
        obs(1, "reader", "GRAPH_TOOL_FAILED", kind="worker", recovered=None),
        obs(2, "writer", "BLOCKED_DEPENDENCY", kind="worker", status="unknown", recovered=None),
        obs(1, code="INVALID_ARGUMENT", recovered=True),
        obs(2, code="EDIT_NO_MATCH"),
        obs(1),
        obs(1, code="GRAPH_SCOPE_DENIED", status="denied", recovered=None),
        obs(1, code="INVALID_ARGUMENT", source="self-reported"),
    )
    row = diagnosis.inspect_grade(g, ATLAS)
    assert row["stage"] == "tool" and row["details"] == ["READ_OFFSET_RANGE"]
    assert row["recovered_tools"] == 1
    assert row["events"][-1]["source"] == "reported" and not row["events"][-1]["code"]
    f = diagnosis.review_facts(g, OTHER)
    assert f["stage"] == "agent" and not f["details"]
    assert all(not r["node"] and not r["code"] for r in f["events"])


def test_legacy_missing_status_is_not_a_success_or_specific_error():
    g = grade(telemetry=Telemetry(tools=["file_read", "private-name"], tool_calls=2))
    row = diagnosis.inspect_grade(g, ATLAS)
    assert row["code"] == "GRAPH_TOOL_FAILED" and row["recorded_tools"] == ["file_read"]
    assert not row["details"] and row["graph_observation"] is None
    assert not row["measured_tools"] and not row["events"]
    assert "private-name" not in str(row)


@pytest.mark.parametrize(
    "code,stage",
    [
        ("SCHEMA_INVALID", "planning"),
        ("MULTIPLE_SINKS", "planning"),
        ("GRAPH_TOOLS_DENIED", "permission"),
        ("CONTEXT_INVALID", "context"),
        ("MISSING_REQUIRED_CONTEXT", "context"),
        ("GRAPH_WRITE_MISSING", "delivery"),
    ],
)
def test_terminal_graph_stage(code, stage):
    assert diagnosis.inspect_grade(grade(code=code), ATLAS)["stage"] == stage


def test_unknowns_budget_priority_and_recovery():
    record = obs(1, recovered=True)
    unknown = grade(record, execution="infrastructure_error", verdict="unknown")
    assert diagnosis.inspect_grade(unknown, ATLAS)["stage"] == "infrastructure"
    limited = grade(record, execution="budget_exceeded", note="limit: run_cost")
    assert diagnosis.inspect_grade(limited, ATLAS)["code"] == "LIMIT_RUN_COST"
    passed = grade(record, execution="completed", verdict="pass")
    f = diagnosis.inspect_grade(passed, ATLAS)
    assert f["stage"] == "passed" and f["recovered_tools"] == 1 and not f["details"]


def test_anonymous_observations_are_bounded_and_cannot_copy_text():
    raw = "privacy-sentinel-123"
    result = diagnosis.review_facts(
        grade(*[obs(1, name=raw) for i in range(15)], note="atlas graph: " + raw), ATLAS
    )
    assert len(result["events"]) == 12 and result["omitted"] == 3
    assert raw not in json.dumps(result)
    with pytest.raises(ValueError):
        obs(1, code=raw)
    assert "</script><img" not in diagnosis.html({"note": "</script><img src=x>"})


def fixture_run(tmp_path):
    exp = Experiment(
        name="demo",
        tasks=["A03"],
        agents=[Agent(name="local", kind="reference")],
        verifier="trusted",
    )
    return engine.execute(exp, tmp_path)


def test_plain_run_cli_is_read_only_and_requires_verified_evidence(tmp_path):
    root = fixture_run(tmp_path)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = CliRunner().invoke(app, ["diagnose", str(root), "--out", str(tmp_path / "report")])
    assert result.exit_code == 0, result.output
    (report,) = (tmp_path / "report").glob("*/report.html")
    data = read_json(report.parent / "summary.json")
    assert data["totals"]["diagnostic_coverage"] is None
    assert data["totals"]["verdicts"] == {"pass": 1} and not data["auto_apply"]
    assert "@@DATA@@" not in report.read_text()
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    facts = review.packet(root)
    assert facts["version"] == 5 and facts["facts"][0]["diagnosis"]["code"] == "PASS"
    path = root / "trials/t00001/receipt.json"
    write_json(path, {**read_json(path), "note": "changed"})
    with pytest.raises(ValueError, match="evidence mismatch"):
        diagnosis.analyze(root)


def test_reject_misbound_regrade_and_matrix(tmp_path):
    root = fixture_run(tmp_path)
    rev = engine.regrade(root, trust_local=True)
    assert diagnosis.analyze(root, rev)["regrade_verified"]
    f = rev / "trials/t00001/grade.json"
    write_json(f, {**read_json(f), "verdict": "fail"})
    with pytest.raises(ValueError, match="regrade disagrees"):
        diagnosis.analyze(root, rev)
    m = read_json(root / "manifest.json")
    m["slots"] *= 2
    write_json(root / "manifest.json", m)
    for run in [diagnosis.analyze, review.packet]:
        with pytest.raises(ValueError, match="slots changed"):
            run(root)


def test_study_reuses_grade_hashes_and_matches_baseline_per_round(tmp_path):
    root = engine.execute(load(Path("configs/study.yaml")), tmp_path)
    expected = study.analyze(root)
    observed = diagnosis.analyze(root)
    assert observed["evidence_sha256"] == expected["evidence_sha256"]
    lost = {
        (c["base"], c["candidate"])
        for d in expected["decisions"]
        for c in d["comparisons"]["all"]["regressions"]
    }
    assert {
        (t["regressed_from"], t["id"]) for t in observed["trials"] if t["regressed_from"]
    } == lost


def test_unknown_exit_code_and_no_private_tool_strings(tmp_path, monkeypatch):
    original = engine.grading.score

    def unknown(*args, **kwargs):
        g = original(*args, **kwargs)
        return type(g).model_validate(
            {**g.model_dump(), "verdict": "unknown", "reason": "untrusted detail"}
        )

    monkeypatch.setattr(engine.grading, "score", unknown)
    root = fixture_run(tmp_path)
    result = CliRunner().invoke(app, ["diagnose", str(root)])
    assert result.exit_code == 2
    (r,) = (root / "diagnostics").glob("*/report.html")
    assert "untrusted detail" not in r.read_text()
    summary = read_json(r.parent / "summary.json")
    assert not summary["totals"]["failures"] and summary["trials"][0]["code"] == "UNKNOWN_VERDICT"


def test_export_probe_sends_only_paths_and_detects_missing_targets(monkeypatch):
    from atlaseval.adapters import atlas

    app_cfg = load(Path("configs/planner.yaml"))
    sample = app_cfg.model_copy(update={"tasks": ["A03"]})
    called = []

    def invoke(args, cwd, timeout, env, stdin):
        called.append(True)
        assert list(env) == ["PATH"] and "-I" in args and args[-1].endswith("atlas_exports.py")
        files, targets = json.loads(stdin)["A03"]
        assert files and targets and all(isinstance(p, str) for p in files + targets)
        assert all((cwd / "A03" / p).is_file() for p in files)
        return 0, json.dumps({"A03": dict(seed_loss=0, export_loss=1, missing_targets=1)}).encode()

    monkeypatch.setattr(atlas, "invoke", invoke)
    assert atlas.probe_exports(sample)["A03"]["missing_targets"] == 1
    assert called
    monkeypatch.setattr(atlas, "invoke", lambda *a: (0, b"{}"))
    with pytest.raises(ValueError, match="incomplete"):
        atlas.probe_exports(sample)
    dag = sample.model_copy(update={"agents": sample.agents[2:]})
    with pytest.raises(ValueError, match="main_direct"):
        atlas.probe_exports(dag)


def test_context_detail_requires_the_failed_producer_and_unresolved_host_event():
    def context(node, code, **kwargs):
        return obs(node, "context_delivery", code, kind="context", status="invalid", **kwargs)

    g = grade(
        obs(1, "reader", "CONTEXT_INVALID", kind="worker", recovered=None),
        obs(2, "writer", "BLOCKED_DEPENDENCY", kind="worker", status="unknown", recovered=None),
        context(1, "CONTEXT_OUTPUT_TRUNCATED"),
        context(2, "CONTEXT_INVALID_JSON"),
        context(1, "CONTEXT_MISSING_FIELD", recovered=True),
        context(1, "CONTEXT_MAX_BYTES_EXCEEDED", source="self-reported"),
        code="CONTEXT_INVALID",
    )
    row = diagnosis.inspect_grade(g, ATLAS)
    assert row["stage"] == "context" and row["code"] == "CONTEXT_INVALID"
    assert row["details"] == ["CONTEXT_OUTPUT_TRUNCATED"]
    assert diagnosis.inspect_grade(g, OTHER)["details"] == []


def test_worker_turns_require_native_attribution_and_an_explicit_stop():
    from atlaseval.agent_trace import project

    info = dict(
        max_turns=8, turns_used=8, request_attempts=9, phase="normal", closeout_enabled=False
    )

    def failure(**data):
        return obs(
            1, "writer", "TASK_EXECUTION_FAILED", kind="worker", worker_execution=info | data
        )

    code = "TASK_EXECUTION_FAILED"
    event = failure(stop_reason="max_turns")
    g = grade(event, code=code)
    row = diagnosis.inspect_grade(g, ATLAS)
    assert row["stage"] == "worker" and row["details"] == ["WORKER_MAX_TURNS"]
    assert row["events"][0]["worker_execution"]["request_attempts"] == 9
    assert (
        project(g, ATLAS, "a" * 64)["events"][1]["worker_execution"]["stop_reason"] == "max_turns"
    )
    assert "worker_execution" not in diagnosis.inspect_grade(g, OTHER)["events"][0]
    for span in [
        failure(),
        failure(stop_reason="success"),
        event.model_copy(update={"source": "self-reported"}),
        event.model_copy(update={"status": "ok"}),
    ]:
        assert not diagnosis.inspect_grade(grade(span, code=code), ATLAS)["details"]
    assert not diagnosis.inspect_grade(grade(event, code="GRAPH_TOOL_FAILED"), ATLAS)["details"]
    blocked = failure(closeout_enabled=True, phase="text_only", closeout_issue="tool_blocked")
    assert diagnosis.inspect_grade(grade(blocked, code=code), ATLAS)["details"] == [
        "CLOSEOUT_TOOL_BLOCKED"
    ]


def test_only_a_native_budget_refusal_explains_graph_budget_failure():
    info = dict(
        max_turns=12,
        turns_used=4,
        request_attempts=4,
        phase="normal",
        closeout_enabled=True,
        admission_rejection=dict(
            remaining_tokens=1,
            raw_prompt_estimate=100,
            scaled_prompt_estimate=115,
            completion_reserve=4096,
            estimated_tokens=4211,
            used_tokens=125,
            reserved_tokens=0,
            written_off_tokens=0,
        ),
    )
    event = obs(1, "writer", "BUDGET_EXHAUSTED", kind="worker", worker_execution=info)
    g = grade(event, code="BUDGET_EXHAUSTED", execution="budget_exceeded")
    row = diagnosis.inspect_grade(g, ATLAS)
    assert row["code"] == "AGENT_BUDGET" and row["details"] == ["WORKER_BUDGET_REJECTED"]
    assert row["events"][0]["worker_execution"]["admission_rejection"]["remaining_tokens"] == 1
    gateway = grade(event, execution="budget_exceeded", note="limit: tokens")
    assert not diagnosis.inspect_grade(gateway, ATLAS)["details"]
