import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval.cli import app
from atlaseval.config import load
from atlaseval.domain import Agent, Experiment
from atlaseval.engine import execute, regrade
from atlaseval.storage import read_json, write_json
from atlaseval.study import _arm, _pairs, analyze, publish


@pytest.fixture
def root(tmp_path):
    return execute(load(Path("configs/study.yaml")), tmp_path)


def test_predeclare_one_change_and_new_problems():
    raw = load(Path("configs/planner.yaml")).model_dump()
    for field, value in [
        ("candidates", ["dag"]),
        ("candidates", ["hint", "hint"]),
        ("candidates", ["unknown"]),
        ("candidates", ["dynamic"]),
        ("holdout_tasks", ["H01", "H01"]),
        ("holdout_tasks", raw["tasks"]),
        ("holdout_tasks", ["absent"]),
    ]:
        with pytest.raises(ValueError):
            Experiment.model_validate({**raw, "study": {**raw["study"], field: value}})
    hint = raw["agents"][3]
    hint["limits"] = {"requests": 30}
    with pytest.raises(ValueError, match="limits"):
        Experiment.model_validate(raw)
    hint["limits"] = raw["agents"][0]["limits"]
    for opts in ({}, {"planner_repairs": 0}, {"read_only_hint": True, "planner_repairs": 1}):
        hint["options"] = opts
        with pytest.raises(ValueError, match="exactly one"):
            Experiment.model_validate(raw)


def test_holdout_cannot_include_a_problem_variant(tmp_path):
    raw = load(Path("configs/study.yaml")).model_dump()
    raw["tasks"] = ["A02", "A02-noise"]
    raw["study"]["holdout_tasks"] = ["A02-noise"]
    with pytest.raises(ValueError, match="variants"):
        execute(Experiment.model_validate(raw), tmp_path)


def test_pairs_count_each_problem_once_and_never_drop_a_bad_repeat():
    rows = []
    for i, (task, wins) in enumerate([("A", True), ("A-noise", True), ("B", False)]):
        for name in ("baseline", "new"):
            for k in [1, 2]:
                rows.append(
                    dict(
                        id=f"{i}-{name}-{k}",
                        agent=name,
                        problem=task[:1],
                        task=task,
                        repeat=k,
                        verdict="pass" if wins == (name == "new") else "fail",
                    )
                )
    p = _pairs(rows, "baseline", "new")
    assert p["delta"] == 0 and p["wins"] == p["losses"] == 1 and len(p["regressions"]) == 2
    rows[0]["verdict"] = "unknown"
    p = _pairs(rows, "baseline", "new")
    assert p["delta"] == -1 and p["excluded"] == ["A"] and p["by_problem"] == {"B": -1}


def test_recovery_is_distinct_from_graph_completion_and_grading():
    agent = Agent(name="r", kind="atlas", mode="planned_dag", options={"planner_repairs": 1})
    row = dict(
        attempts=2,
        first_error="SCHEMA_INVALID",
        schema_valid=True,
        frozen=True,
        graph_completed=True,
        verdict="fail",
        category="behavior",
        cost=0.15,
        tokens=9,
    )
    rows = [row, {**row, "graph_completed": False, "frozen": False}, {**row, "verdict": "pass"}]
    a = _arm(agent, rows)
    d = a["dag"]
    assert (d["retries"], d["retry_valid"], d["retry_frozen"], d["retry_passed"]) == (3, 3, 2, 1)
    assert d["completed"] == 2 and a["passed"] == 1
    assert a["tokens_per_pass"] == 27 and a["cost_per_pass"] == pytest.approx(0.45)


def test_study_cli_and_full_regrade(root):
    before = {p: p.read_bytes() for p in root.glob("trials/*/*.json")}
    rev = regrade(root, trust_local=True)
    result = CliRunner().invoke(app, ["study", str(root), "--regrade", str(rev)])
    assert result.exit_code == 0, result.output
    dest = rev / "study"
    assert (dest / "report.html").is_file() and (dest / "report.md").is_file()
    item = json.loads((dest / "decisions.jsonl").read_text())
    assert item["state"] == "replicate" and item["factor"] == "retries"
    assert item["regrade_verified"] and not item["auto_apply"] and item["manual_approval"]
    assert item["comparisons"]["holdout"]["wins"] == 2
    data = read_json(dest / "summary.json")
    assert item["evidence_sha256"] == data["evidence_sha256"]
    assert data["splits"]["all"]["once"]["dag"] is None
    assert all(p.read_bytes() == v for p, v in before.items())
    grade = next(rev.glob("trials/*/grade.json"))
    write_json(grade, {**read_json(grade), "reason": "changed"})
    with pytest.raises(ValueError, match="regrade disagrees"):
        analyze(root, rev)


@pytest.mark.parametrize("change", ["matrix", "schedule", "receipt", "submission"])
def test_refuses_inconsistent_evidence(root, change):
    manifest = root / "manifest.json"
    data = read_json(manifest)
    if change == "matrix":
        data["experiment"]["name"] = "altered"
        write_json(manifest, data)
    elif change == "schedule":
        data["slots"].pop()
        write_json(manifest, data)
    elif change == "receipt":
        f = next(root.glob("trials/*/receipt.json"))
        write_json(f, {**read_json(f), "note": "changed"})
    else:
        f = next(root.glob("trials/*/submission/answer.txt"))
        f.write_text("altered")
    with pytest.raises(ValueError):
        publish(root)
    assert not (root / "study").exists()


def test_missing_is_unknown_and_blocks_suggestion(root):
    first = next(root.glob("trials/*/grade.json"))
    first.rename(first.with_suffix(".bak"))
    result = CliRunner().invoke(app, ["study", str(root)])
    assert result.exit_code == 2
    data = read_json(root / "study/summary.json")
    assert data["decisions"][0]["state"] == "incomplete"
    assert sum(a["unknown"] for a in data["splits"]["all"].values()) == 1


def test_untriggered_policy_does_not_explain_a_loss():
    from atlaseval.study import _decision

    base = Agent(name="dag", kind="atlas", mode="planned_dag")
    repair = base.model_copy(update={"name": "repair", "options": {"planner_repairs": 1}})
    rows = []
    for i, split in enumerate(("development", "holdout")):
        for a in (base, repair):
            rows.append(
                dict(
                    id=f"{i}-{a.name}",
                    agent=a.name,
                    repeat=1,
                    problem=str(i),
                    task=str(i),
                    split=split,
                    verdict="pass" if a == base else "fail",
                    attempts=1,
                    forbidden=0,
                )
            )
    groups = {"all": rows, "development": rows[:2], "holdout": rows[2:]}

    def decide():
        return _decision(base, repair, "planner_repairs", groups, None)

    d = decide()
    assert d["state"] == "not_exercised" and not d["exposure"]["triggered"]
    assert len(d["comparisons"]["all"]["regressions"]) == 2
    rows[-1]["attempts"] = 2
    assert decide()["state"] == "regression"
    rows[-1]["forbidden"] = 1
    assert decide()["state"] == "write_violation"


def test_unknown_arms_and_multiple_changes_are_not_mixed_in_a_comparison():
    exp = load(Path("configs/planner.yaml"))
    assert exp.study.baseline == "dag" and exp.study.candidates == ["hint", "repair"]
    assert set(exp.study.holdout_tasks) == {"H01", "H02"}


@pytest.mark.parametrize(
    "agent,explicit",
    [
        (Agent(name="a", kind="lab"), {"retries": 1}),
        (Agent(name="a", kind="atlas", mode="main_dynamic"), {"workers": 2}),
    ],
)
def test_explicit_default_cannot_count_as_a_change(agent, explicit):
    from atlaseval.domain import PairedStudy

    with pytest.raises(ValueError, match="exactly one"):
        PairedStudy.factor(agent, agent.model_copy(update={"options": explicit}))
