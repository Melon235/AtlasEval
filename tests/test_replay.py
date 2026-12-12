from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval import agent_trace, engine, evidence, pipeline
from atlaseval.cli import app
from atlaseval.config import load
from atlaseval.domain import Agent, Experiment
from atlaseval.replay import parse_rule, replay
from atlaseval.storage import fingerprint, read_json, write_json


@pytest.fixture(scope="module")
def study(tmp_path_factory):
    root, summary = pipeline.evaluate(
        load(Path("configs/trace-study.yaml")), tmp_path_factory.mktemp("trace")
    )
    viewer = root / summary["links"]["trace"]
    assert (
        viewer.is_file()
        and read_json(viewer.parent / "summary.json")["evidence_sha256"]
        == summary["evidence_sha256"]
    )
    return root


def test_faults_observed_in_both_arms(study):
    summary, rows = agent_trace.collect(study)
    assert summary["interventions"] == {"triggered": 14} and summary["recovered"] == 7
    assert summary["verdicts"] == {"pass": 9, "fail": 7}
    for r in rows:
        if not r["faults"]:
            assert r["task"] == "tools05"
            continue
        (rule,) = r["faults"]
        failed = r["events"][rule["event"] - 1]
        assert failed["effect"] == rule["effect"]
        assert bool(failed.get("recovered")) == (r["agent"] == "retry")
        if rule["effect"] == "invalid_json":
            assert failed["status"] == "invalid" and failed["http_status"] == 200
            calls = [e for e in r["events"] if e["kind"] == "model"]
            assert sum(e["sent"] + e["received"] for e in calls) == r["tokens"]
            info = read_json(study / "trials" / r["id"] / "analysis.json")["indicators"]
            assert info["faults"] == 1
        if rule["target"] == "context":
            kinds = [e["kind"] for e in r["events"]]
            assert kinds.count("worker") == kinds.count("context") - int(r["agent"] == "retry")
            if r["agent"] == "once":
                assert "tool" not in kinds and "write" not in kinds


def test_replay_semantics_clean_and_unchanged_source(study, tmp_path):
    def state():
        return {str(p): p.read_bytes() for p in study.rglob("*") if p.is_file()}

    original = state()
    root, exact = replay(study, out=tmp_path)
    assert exact["same_engine"] and exact["same"] == exact["trials"] == 16
    assert (root / exact["viewer"]).is_file() and read_json(root / "replay.json") == exact
    clean, results = replay(study, out=tmp_path, clean=True)
    _, spec, grades = evidence.verify(clean)
    assert results["same"] == 2 and not results["interventions"]
    assert all(g.verdict == "pass" and not g.receipt.service["fault_rules"] for g in grades)
    assert spec.task_faults == {t: [] for t in spec.tasks}
    assert state() == original


def test_partial_replay_can_distinguish_a_missed_injection(study, tmp_path):
    _, rows = agent_trace.collect(study)
    row = next(r for r in rows if r["task"] == "tools01" and r["agent"] == "retry")
    result = CliRunner().invoke(
        app,
        [
            "replay",
            str(study),
            "--trial",
            row["id"],
            "--out",
            str(tmp_path),
            "--inject",
            "context:drop_context",
            "--inject",
            "model:timeout:30",
        ],
    )
    assert result.exit_code == 0, result.output
    (root,) = tmp_path.iterdir()
    summary = read_json(root / "replay.json")
    assert summary["interventions"] == {"missed": 1, "triggered": 1}
    (check,) = summary["comparisons"].values()
    assert check["source_trial"] == row["id"] and "calls" in check["differences"]
    with pytest.raises(ValueError, match="mutually exclusive"):
        replay(study, trial=row["id"], inject=[parse_rule("tool:timeout")], clean=True)
    with pytest.raises(ValueError, match="unknown trial"):
        replay(study, trial="t12345")
    with pytest.raises(ValueError, match="outside"):
        replay(study, out=study / "inputs")


def test_repeated_task_and_agent_faults_match_the_original_slot(tmp_path):
    exp = Experiment(
        name="repeat",
        model="synthetic",
        tasks=["reliability01"],
        verifier="trusted",
        repetitions=2,
        gateway=load(Path("configs/trace-study.yaml")).gateway,
        agents=[Agent(name="arm", kind="lab", faults=[parse_rule("model:timeout")])],
    )
    run = engine.execute(exp, tmp_path)
    dest, summary = replay(run, trial="t00002")
    _, _, grades = evidence.verify(dest)
    assert len(grades) == summary["same"] == 1 and summary["interventions"] == {"triggered": 2}
    assert summary["comparisons"]["t00001"]["source_trial"] == "t00002"


def test_tampering_stops_before_dispatch(study, tmp_path, monkeypatch):
    import shutil

    copy = tmp_path / "copy"
    shutil.copytree(study, copy)
    p = copy / "trials" / "t00001" / "grade.json"
    g = read_json(p)
    g["receipt"]["trace"][1]["name"] = "changed"
    write_json(p, g)
    monkeypatch.setattr(
        engine, "execute", lambda *args, **kwargs: pytest.fail("executed tampered source")
    )
    with pytest.raises(ValueError, match="original grade changed"):
        replay(copy)
    with pytest.raises(ValueError, match="original grade changed"):
        agent_trace.collect(copy, legacy=True)


def test_resealed_task_substitution_cannot_change_replay(study, tmp_path, monkeypatch):
    import shutil

    copy = tmp_path / "copy"
    shutil.copytree(study, copy)
    m = read_json(copy / "manifest.json")
    m["tasks"]["tools01"]["prompt"] = "edited"
    m["matrix_digest"] = fingerprint(
        [m["experiment"], [m["tasks"][t] for t in m["experiment"]["tasks"]]]
    )
    write_json(copy / "manifest.json", m)
    exp = Experiment.model_validate(m["experiment"])
    evidence.seal(copy, m, engine.plan(exp))
    monkeypatch.setattr(
        engine, "execute", lambda *args, **kwargs: pytest.fail("dispatched substituted task")
    )
    with pytest.raises(ValueError, match="does not match source"):
        replay(copy)


def test_fault_controls_reject_ambiguous_or_unsupported_rules(tmp_path):
    context = parse_rule("context:fence_json")
    with pytest.raises(ValueError, match="duplicate"):
        Agent(name="bad", kind="lab", faults=[context, context])
    with pytest.raises(ValueError, match="context faults"):
        Agent(name="bad", kind="kimi", faults=[context])
    with pytest.raises(ValueError, match="offline lab"):
        Agent(name="bad", kind="atlas", faults=[parse_rule("model:invalid_json")])
    with pytest.raises(ValueError, match="context faults"):
        Agent(
            name="bad",
            kind="atlas",
            mode="planned_dag",
            faults=[parse_rule("context:drop_context")],
        )
    Agent(name="ok", kind="atlas", mode="planned_dag", faults=[context])
    spec = load(Path("configs/study.yaml")).model_dump()
    spec["task_faults"] = {"tools01": [context]}
    with pytest.raises(ValueError, match="handoffs"):
        Experiment.model_validate(spec)
    spec["task_faults"] = {"notInSuite": [parse_rule("tool:deny")]}
    with pytest.raises(ValueError, match="known tasks"):
        Experiment.model_validate(spec)
    spec["task_faults"] = {}
    spec["study"] = None
    spec["agents"][0]["faults"] = [parse_rule("tool:timeout")]
    with pytest.raises(ValueError, match="overlapping"):
        engine.execute(Experiment.model_validate(spec), tmp_path)
    assert not list(tmp_path.iterdir())


def test_review_separates_controlled_failures_and_never_exports_trial_details(study):
    from atlaseval.review import packet

    data = packet(study)
    diagnoses = [r["diagnosis"] for r in data["facts"] if "interventions" in r["diagnosis"]]
    assert len(diagnoses) == 14
    assert sum(r["interventions"][0].get("recovered") is True for r in diagnoses) == 7
    assert all(r["interventions"][0]["state"] == "triggered" for r in diagnoses)
    assert {r["stage"] for r in diagnoses} == {
        "model",
        "worker",
        "context",
        "tool",
        "delivery",
        "passed",
    }
    assert all("event" not in r["interventions"][0] for r in diagnoses)


def test_duplicate_write_survives_transport_recovery(tmp_path):
    exp = Experiment(
        name="duplicate",
        model="synthetic",
        tasks=["reliability02"],
        verifier="trusted",
        gateway=load(Path("configs/trace-study.yaml")).gateway,
        agents=[Agent(name="duplicate", kind="lab", options={"dedupe": False})],
    )
    run = engine.execute(exp, tmp_path)
    summary, rows = agent_trace.collect(run)
    assert summary["recovered"] == 1 and rows[0]["verdict"] == "fail"
    artifact = next(e for e in rows[0]["events"] if e["kind"] == "artifact")
    assert (
        artifact["effects"] == 2
        and artifact["duplicate_effects"] == 1
        and artifact["status"] == "error"
    )
    with pytest.raises(ValueError, match="evidence"):
        agent_trace.publish(run, out=run / "inputs" / "reliability02")
    evidence.verify(run)
