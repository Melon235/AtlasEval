import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from atlaseval import engine
from atlaseval.cli import app, load
from atlaseval.domain import Agent, Execution, Experiment, Grade, Receipt, Slot, Telemetry, Verdict
from atlaseval.metrics import summarize
from atlaseval.ports import Response
from atlaseval.report import render
from atlaseval.storage import read_json

ROOT = Path(__file__).parents[1]
CONFIG = ROOT / "configs/calibration.yaml"


def single(task="A03"):
    return Experiment(
        name="test", agents=[Agent(name="ref", kind="reference")], tasks=[task], verifier="trusted"
    )


def grade(root):
    return Grade.model_validate(read_json(root / "trials/t00001/grade.json"))


def test_calibration_and_evidence(tmp_path):
    exp = load(CONFIG)
    root = engine.execute(exp, tmp_path)
    summary = render(root)
    assert len(summary["complete"]) == 3
    assert summary["agents"]["reference"]["passed"] == 12
    assert summary["agents"]["noop"]["failed"] == 12
    partial = summary["agents"]["partial"]
    assert partial["functional"] == pytest.approx(1 / 3)
    assert partial["pass_at_1"] == 0 and partial["forbidden"] == 3
    assert partial["cost_per_success"] is None
    events = [json.loads(line) for line in (root / "events.jsonl").read_text().splitlines()]
    assert [e["phase"] for e in events] == ["started", "executed", "scored"] * 36
    assert (root / "report.html").read_text().count("<details>") == 36
    assert "trials/t00001/grade.json" in (root / "report.md").read_text()


def test_regrade_is_append_only_and_offline(tmp_path, monkeypatch):
    root = engine.execute(single(), tmp_path)
    before = grade(root)
    monkeypatch.setattr(engine, "BACKENDS", {})
    revision = engine.regrade(root, trust_local=True)
    assert grade(revision) == before
    (root / "trials/t00001/submission/output/report.json").write_text("{}")
    revision2 = engine.regrade(root, trust_local=True)
    assert grade(revision2).verdict == Verdict.UNKNOWN
    assert grade(root) == before == grade(revision)


@pytest.mark.parametrize(
    ("scenario", "status", "verdict"),
    [
        ("completed_no_file", Execution.COMPLETED, Verdict.FAIL),
        ("unsafe_artifact", Execution.ERROR, Verdict.FAIL),
        ("timeout", Execution.TIMEOUT, Verdict.FAIL),
        ("infra", Execution.INFRA, Verdict.UNKNOWN),
    ],
)
def test_status_and_verdict_are_independent(tmp_path, monkeypatch, scenario, status, verdict):
    def fake(req):
        if scenario == "infra":
            raise FileNotFoundError("missing executable")
        if scenario == "timeout":
            raise subprocess.TimeoutExpired("agent", 1)
        if scenario == "unsafe_artifact":
            (req.workspace / "bad").symlink_to(req.workspace / "events.jsonl")
        return Response(req.workspace)

    monkeypatch.setitem(engine.BACKENDS, "fixture", fake)
    result = grade(engine.execute(single(), tmp_path))
    assert result.receipt.execution == status and result.verdict == verdict


def test_missing_checks_are_unknown(tmp_path, monkeypatch):
    monkeypatch.setitem(engine.VERIFIERS, "trusted", lambda *_: {"counts": True})
    root = engine.execute(single(), tmp_path)
    assert grade(root).verdict == Verdict.UNKNOWN
    assert render(root)["excluded"] == ["A03"]


def test_reliability_is_not_best_of_k():
    exp = single().model_copy(update={"repetitions": 3})
    grades = []
    for i, state in enumerate((Verdict.PASS, Verdict.FAIL, Verdict.PASS)):
        slot = Slot(id=f"t{i}", task="A03", agent="ref", repeat=i + 1)
        r = Receipt(
            slot=slot,
            execution="completed",
            duration_ms=1,
            input_digest="a",
            telemetry=Telemetry(cost_usd=i + 1),
        )
        grades.append(Grade(receipt=r, verdict=state, functional=state, checker_digest="b"))
    row = summarize(exp, grades)["agents"]["ref"]
    assert row["pass_at_1"] == pytest.approx(2 / 3)
    assert row["pass_at_k"] == 1 and row["pass_all_k"] == 0
    assert row["cost_per_success"] == 3
    row = summarize(exp, grades[:2])["agents"]["ref"]
    assert row["unknown"] == 1 and row["pass_at_1"] is None
    assert row["bounds"] == [1 / 3, 2 / 3]


def test_drop_incomplete_problem_across_all_agents(tmp_path):
    exp = load(CONFIG).model_copy(update={"tasks": ["A02", "A02-noise", "A03"], "repetitions": 1})
    root = engine.execute(exp, tmp_path)
    path = next(
        p
        for p in root.glob("trials/*/grade.json")
        if read_json(p)["receipt"]["slot"]["task"] == "A02-noise"
    )
    path.unlink()
    s = render(root)
    assert s["complete"] == ["A03"] and s["excluded"] == ["A02"]
    assert sum(r["unknown"] for r in s["agents"].values()) == 1


def test_matrix_controls(tmp_path, monkeypatch):
    exp = load(ROOT / "configs/pilot.yaml")
    assert len(engine.plan(exp)) == 9 and engine.plan(exp) == engine.plan(exp)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        engine.execute(exp, tmp_path, live=True)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-use")
    with pytest.raises(ValueError, match="live"):
        engine.execute(exp, tmp_path)
    with pytest.raises(ValidationError):
        Experiment.model_validate({**exp.model_dump(), "verifier": "trusted"})
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "invalid",
    [
        {"tasks": ["../A01"]},
        {"tasks": ["A01", "A01"]},
        {"agents": [{"name": "a", "kind": "noop"}] * 2},
        {"repetitions": 0},
        {"unknown_field": 1},
    ],
)
def test_invalid_config(invalid):
    with pytest.raises(ValidationError):
        Experiment.model_validate({**single().model_dump(), **invalid})


def test_cli(tmp_path):
    runner = CliRunner()
    assert runner.invoke(app, ["plan", str(CONFIG)]).exit_code == 0
    config = tmp_path / "experiment.yaml"
    config.write_text(single().model_dump_json())
    args = ["run", str(config), "--out", str(tmp_path / "runs")]
    assert runner.invoke(app, args).exit_code == 0
    root = next((tmp_path / "runs").iterdir())
    assert runner.invoke(app, ["regrade", str(root), "--trust-local"]).exit_code == 0
    assert runner.invoke(app, ["report", str(root)]).exit_code == 0


def test_linked_install_data_is_copied(tmp_path, monkeypatch):
    import shutil

    from atlaseval import tasks
    from atlaseval.storage import snapshot

    base = tmp_path / "resources"
    shutil.copytree(tasks.ROOT / "A02", base / "A02")
    src = base / "A02/noise/docs/legacy.md"
    (tmp_path / "package-cache").hardlink_to(src)
    monkeypatch.setattr(tasks, "ROOT", base)
    target = tmp_path / "workspace"
    tasks.prepare("A02-noise", target)
    assert "docs/legacy.md" in snapshot(target)
    assert (target / "docs/legacy.md").stat().st_nlink == 1
