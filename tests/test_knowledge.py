import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval import agent_trace, engine, evidence, knowledge, pipeline, process_metrics
from atlaseval.cli import app
from atlaseval.config import load
from atlaseval.domain import (
    Agent,
    Experiment,
    GatewayConfig,
    Grade,
    Receipt,
    Slot,
    Span,
    Task,
    Telemetry,
)
from atlaseval.gateway import Ledger, Meter
from atlaseval.storage import read_json, write_json


def lines(p):
    return [json.loads(line) for line in p.read_text().splitlines()]


@pytest.fixture(scope="module")
def study(tmp_path_factory):
    root, top = pipeline.evaluate(
        load(Path("configs/knowledge.yaml")), tmp_path_factory.mktemp("knowledge")
    )
    dest = (root / top["links"]["knowledge"]).parent
    assert top["evidence_sha256"] == read_json(dest / "summary.json")["evidence_sha256"]
    assert root / top["links"]["documents"] == dest / "README.md"
    (revision,) = (root / "regrades").iterdir()
    return root, dest, revision


def test_complete_offline_bundle(study):
    root, folder, rev = study
    data = knowledge.verify_export(root, folder, rev)
    assert data["trials"] == 32 and data["integrity"] == "sealed" and data["regrade_verified"]
    assert data["agents"]["once"]["passed"] == 2 and data["agents"]["retry"]["passed"] == 16
    assert len(list(folder.glob("*.md"))) == 12
    assert "+87.5 个百分点" in (folder / "regression-analysis.md").read_text()
    assert "__KNOWLEDGE_DATA__" not in (folder / "report.html").read_text()
    claims = lines(folder / "knowledge.jsonl")
    index = read_json(folder / "evidence-index.json")
    assert len({c["id"] for c in claims}) == len(claims)
    assert set(data["counts"]) == {"fact", "hypothesis", "recommendation"}  # One generator.
    trace_summary, traces = agent_trace.collect(root, rev)
    assert index["evidence_sha256"] == data["evidence_sha256"] == trace_summary["evidence_sha256"]
    for trace in traces:
        record = index["trials"][trace["id"]]
        assert record["grade_sha256"] == trace["grade_sha256"]
        assert record["events"] and max(record["events"]) <= len(trace["events"])
    for c in claims:
        assert c["source"] == "simulation" and c["evidence_sha256"] == data["evidence_sha256"]
        assert c["refs"] and not c["auto_apply"]
        assert all(index["trials"][i]["agent"] == c["agent"] for i in c["refs"])
        assert all(index["trials"][i]["mode"] == c["condition"] for i in c["refs"])
    with pytest.raises(ValueError, match="mismatch"):
        knowledge.verify_export(root, folder)


def test_measurements_and_denominators(study):
    root, folder, rev = study
    data = read_json(folder / "summary.json")
    rows = lines(folder / "process.jsonl")
    once, retry = (data["agents"][k] for k in ("once", "retry"))
    assert set(once["profile"]) == set(process_metrics.DIMENSIONS) and len(once["profile"]) == 10
    assert len(retry["process"]) == len(process_metrics.INDICATORS)
    assert (
        once["profile"]["safety"]["value"] == 1 and once["profile"]["safety"]["coverage"] == 2 / 16
    )
    assert once["profile"]["recovery"]["value"] == 0 and retry["profile"]["recovery"]["value"] == 1
    assert retry["profile"]["recovery"]["n"] == 14
    assert (
        retry["profile"]["verification"]["n"] == 6
        and retry["profile"]["verification"]["value"] == 1
    )
    assert (
        once["profile"]["verification"]["n"] == 2 and once["profile"]["verification"]["value"] == 0
    )
    assert (
        retry["profile"]["planning"]["value"] is None and once["profile"]["memory"]["value"] is None
    )
    assert retry["cost_per_success"] == retry["cost"] / 16
    assert (
        once["profile"]["efficiency"]["value"]
        == sum(r["measures"]["tokens"] for r in rows if r["agent"] == "once") / 2
    )
    for r in rows:
        m = r["measures"]
        if r["agent"] == "retry" and r["task"] == "tools01":
            assert m["retry_count"] == 1 and 0 < m["retry_tokens"] < m["tokens"]
        if r["task"] == "tools03":
            assert m["handoff_delivery"] == int(r["agent"] == "retry")
        if r["task"] == "tools04" and r["agent"] == "retry":
            assert m["repeat_after_success"] == 0 and m["retry_count"] == 1
    (pair,) = data["fairness"]["pairs"]
    assert pair["declared"] and pair["delta"] == 0.875 and len(pair["gains"]) == 14
    assert pair["checks"]["independence"] == "limited" and pair["ci95"] is None
    assert pair["status"] == "descriptive" and not pair["tools_comparable"]


@pytest.mark.parametrize(
    "name",
    [
        "summary.json",
        "knowledge.jsonl",
        "process.jsonl",
        "fairness.md",
        "report.html",
        "evidence-index.json",
        "unexpected.md",
    ],
)
def test_export_tamper_detection(study, name, tmp_path):
    root, folder, rev = study
    other = tmp_path / "changed"
    shutil.copytree(folder, other)
    with (other / name).open("a") as file:
        file.write(" ")
    with pytest.raises(ValueError):
        knowledge.verify_export(root, other, rev)


def test_source_tamper_and_protected_output(study, tmp_path):
    root, folder, _ = study
    with pytest.raises(ValueError, match="inside original"):
        knowledge.publish(root, out=root / "trials" / "t00001")
    copy = tmp_path / "altered"
    shutil.copytree(root, copy)
    (copy / "trials" / "t00001" / "trace.jsonl").write_text("modified")
    with pytest.raises(ValueError, match="trial exports"):
        knowledge.publish(copy, legacy=True)
    with pytest.raises(ValueError, match="trial exports"):
        knowledge.verify_export(copy, folder)


def test_offline_anonymous_export_and_legacy_policy(tmp_path):
    runner = CliRunner()
    exp = load(Path("configs/portable.yaml"))
    spec = exp.model_dump()
    task = spec["tasks"][0]
    case = spec["cases"][task]
    case.update(category="memory", prompt="Do not publish my private prompt")
    command = spec["agents"][0]
    command["name"] = "PrivateAgent"
    command["command"][-1] = command["command"][-1].replace('"sum"', '"secret-tool-name"')
    spec.update(name="PrivateExperiment", tasks=["SecretTask"], cases={"SecretTask": case})
    root = engine.execute(Experiment.model_validate(spec), tmp_path, allow_command=True)
    out = tmp_path / "reports"
    cmd = ["knowledge", str(root), "--out", str(out), "--anonymous"]
    result = runner.invoke(app, cmd)
    assert result.exit_code == 0, result.output
    (dest,) = out.iterdir()
    report = read_json(dest / "summary.json")
    a = report["agents"]["S1"]
    assert a["reported_tools"] == 1 and a["profile"]["tool_use"]["value"] is None
    assert a["profile"]["memory"]["value"] == 1
    for f in dest.iterdir():
        assert all(
            v not in f.read_text()
            for v in (
                "PrivateAgent",
                "PrivateExperiment",
                "private prompt",
                "secret-tool-name",
                "SecretTask",
                "values.json",
            )
        )
    assert runner.invoke(app, ["verify-knowledge", str(root), str(dest)]).exit_code == 0
    (root / "seal.json").unlink()
    assert runner.invoke(app, [*cmd, "--legacy"]).exit_code == 2
    m = read_json(root / "manifest.json")
    m["schema"] = 2
    write_json(root / "manifest.json", m)
    assert runner.invoke(app, cmd).exit_code == 2
    result = runner.invoke(app, [*cmd, "--legacy"])
    assert result.exit_code == 0, result.output
    (old,) = [x for x in out.iterdir() if x != dest]
    assert knowledge.verify_export(root, old, legacy=True)["integrity"] == "legacy"


def test_templates_repeats_and_unknown_bounds(tmp_path):
    exp = load(Path("configs/calibration.yaml"))
    root = engine.execute(exp, tmp_path)
    data, rows, claims, _ = knowledge.analyze(root)
    assert data["fairness"]["problems"] == 3 and data["trials"] == 36
    assert any(c["kind"] == "pattern" and c["problems"] == 3 for c in claims)
    for c in claims:
        if c["kind"] == "pattern":
            assert c["problems"] >= 2
    assert all(
        p["problems"] == 3 and p["checks"]["sample"] == "limited" for p in data["fairness"]["pairs"]
    )
    assert data["agents"]["reference"]["profile"]["execution"]["problems"] == 3
    # Mark one control trial inconclusive using the same schema as an infra error.
    slot = next(r for r in rows if r["agent"] == "noop" and r["task"] == "A02-noise")
    path = root / "trials" / slot["id"] / "grade.json"
    g = read_json(path)
    g["verdict"] = "unknown"
    write_json(path, g)
    evidence.seal(root, read_json(root / "manifest.json"), engine.plan(exp))
    data, _, claims, _ = knowledge.analyze(root)
    assert data["unknown"] == 1
    for pair in data["fairness"]["pairs"]:
        assert pair["problems"] == (2 if "noop" in (pair["left"], pair["right"]) else 3)
    assert all(
        c["kind"] in ("fact", "recommendation") and c["topic"] == "gap"
        for c in claims
        if slot["id"] in c["refs"]
    )
    result = CliRunner().invoke(app, ["knowledge", str(root)])
    assert result.exit_code == 2 and list((root / "knowledge").glob("*/summary.json"))


def test_gateway_readback_applies_to_last_committed_key():
    ledger = Ledger(GatewayConfig(input_per_million=2, output_per_million=8))
    meter = Meter(ledger, Agent(name="lab", kind="lab"), "synthetic", 30)
    meter.tool({"op": "status", "key": "x"})
    assert not meter.checked_keys
    write = {"op": "write", "key": "x", "value": 1, "idempotency_key": "once"}
    meter.tool(write)
    meter.tool({"op": "status", "key": "y"})
    assert not meter.checked_keys
    meter.tool({"op": "status", "key": "x"})
    meter.tool(write)
    assert meter.checked_keys == {"x"} and len(meter.effects) == 1
    meter.tool({**write, "idempotency_key": "twice"})
    assert not meter.checked_keys and len(meter.effects) == 2


def test_native_and_atif_measurements_do_not_infer_outcomes():
    task = Task(
        id="A",
        problem="A",
        prompt="private",
        allowed=[],
        checks=["check"],
        input_digest="f",
        checker_digest="h",
    )

    def make(kind, spans, t=Telemetry()):
        agent = Agent(name="a", kind=kind, mode="planned_dag" if kind == "atlas" else "main_direct")
        receipt = Receipt(
            slot=Slot(id="t00001", agent="a", task="A", repeat=1),
            execution="completed",
            duration_ms=90,
            input_digest="f",
            trace=spans,
            telemetry=t,
        )
        g = Grade(receipt=receipt, verdict="pass", functional="pass", checker_digest="h")
        return process_metrics.measure(g, agent_trace.project(g, agent, "h"), task, agent)

    unknown = Span(source="atif", kind="tool", name="Read", signature="a")
    ok = unknown.model_copy(update={"status": "ok"})
    assert make("qwen", [unknown, ok])["profile"]["tool_use"] is None
    assert make("kimi", [ok, ok])["measures"]["repeat_after_success"] == 0.5
    native = make(
        "atlas",
        [
            Span(
                kind="context",
                name="json_handoff",
                source="atlas-dag",
                status="invalid",
                recovered=True,
            )
        ],
        Telemetry(
            plan_digest="b" * 64,
            planner_attempts=2,
            workers_started=2,
            workers_completed=1,
            planned_nodes=3,
        ),
    )
    assert native["profile"]["planning"] == 1 and native["profile"]["collaboration"] == 0.5
    assert (
        native["measures"]["planned_node_coverage"] == 2 / 3
        and native["measures"]["handoff_delivery"] == 1
    )
    assert native["profile"]["verification"] is None
    assert native["measures"]["retry_tokens"] is None


def test_accounts_and_returned_models_are_compared_per_pair(tmp_path):
    spec = load(Path("configs/knowledge.yaml")).model_dump()
    spec.update(study=None, tasks=["tools01"], repetitions=1)
    spec["task_faults"] = {}
    spec["agents"][0]["limits"]["requests"] = 3
    exp = Experiment.model_validate(spec)
    root = engine.execute(exp, tmp_path)
    summary, _, _, _ = knowledge.analyze(root)
    p = summary["fairness"]["pairs"][0]
    assert p["checks"]["budget"] == "different" and p["status"] == "blocked"
    for name in ["receipt.json", "grade.json"]:
        path = root / "trials" / "t00001" / name
        data = read_json(path)
        data.get("receipt", data)["telemetry"]["returned_models"] = ["uncontrolled"]
        write_json(path, data)
    evidence.seal(root, read_json(root / "manifest.json"), engine.plan(exp))
    summary, _, _, _ = knowledge.analyze(root)
    assert summary["fairness"]["pairs"][0]["checks"]["model"] == "different"
