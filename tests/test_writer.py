from pathlib import Path

import pytest
import yaml

from atlaseval import engine, tasks
from atlaseval.adapters.atlas_dag import WRITER_HINT_SHA256, WRITER_READ_HINT
from atlaseval.domain import Agent, Experiment, PairedStudy
from atlaseval.study import _arm, _decision


def test_live_contract_is_the_predeclared_matrix():
    spec = yaml.safe_load(Path("docs/p0-study.yaml").read_text())
    exp = Experiment.model_validate(yaml.safe_load(Path("configs/p0.yaml").read_text()))
    assert {a.name: {"mode": a.mode, "options": a.options} for a in exp.agents} == spec["arms"]
    assert exp.study.baseline == "hint" and exp.study.candidates == ["writer"]
    assert exp.study.holdout_tasks == sum(spec["tasks"]["holdout"].values(), [])
    assert exp.tasks == spec["tasks"]["development"] + exp.study.holdout_tasks
    assert WRITER_READ_HINT == spec["comparison"]["planner_suffix"]
    fixed = spec["controls"]
    assert all(a.limits.model_dump(exclude_none=True) == fixed["limits"] for a in exp.agents)
    assert exp.gateway.run_cost == fixed["proposed_run_limit_cny"]
    for k in ("thinking", "reasoning_effort", "token_estimator", "max_output"):
        assert getattr(exp.gateway, k) == fixed[k]
    assert exp.verifier == "docker" and exp.timeout_seconds == fixed["timeout_seconds"]
    assert exp.model == fixed["model"]
    for k in ("seed", "jobs", "repetitions"):
        assert getattr(exp, k) == spec["schedule"][k]
    assert len(engine.plan(exp)) == 180


@pytest.mark.parametrize(
    "mode,value",
    [("main_direct", True), ("main_dynamic", True), ("planned_dag", 1), ("planned_dag", "true")],
)
def test_invalid_writer_option(mode, value):
    with pytest.raises(ValueError):
        Agent(kind="atlas", mode=mode, name="test", options={"writer_read_hint": value})


def test_default_and_exposure():
    base = Agent(kind="atlas", mode="planned_dag", name="a")
    with pytest.raises(ValueError):
        PairedStudy.factor(base, base.model_copy(update={"options": {"writer_read_hint": False}}))
    other = base.model_copy(update={"name": "b", "options": {"writer_read_hint": True}})
    rows = [
        dict(
            agent=a,
            task=str(i),
            problem=str(i),
            repeat=1,
            id=a + str(i),
            verdict="pass",
            attempts=1,
            forbidden=0,
            writer_read_hint_sent=a == "b",
            writer_read_hint_sha256=WRITER_HINT_SHA256 if a == "b" else None,
        )
        for i in range(2)
        for a in ("a", "b")
    ]

    def check():
        return _decision(
            base,
            other,
            "writer_read_hint",
            dict(all=rows, holdout=rows[2:], development=rows[:2]),
            None,
        )

    assert check()["exposure"]["triggered"] == ["b0", "b1"]
    rows[0]["writer_read_hint_sent"] = True
    assert check()["state"] == "incomplete"
    rows[0]["writer_read_hint_sent"] = False
    rows[1]["writer_read_hint_sha256"] = "0" * 64
    assert check()["state"] == "incomplete"


def test_missing_read_denominator():
    agent = Agent(kind="atlas", mode="planned_dag", name="a")
    rows = [
        dict(
            schema_valid=True,
            writer_target_count=n,
            writer_targets_without_read=m,
            category="behavior",
            verdict="fail",
        )
        for n, m in [(2, 1), (1, 0), (0, 0), (None, None)]
    ]
    d = _arm(agent, rows)["dag"]
    assert d["writer_missing_read_rate"] == 0.5 and d["writer_observed"] == 2
    assert d["writer_targets_unknown"] == d["no_write_targets"] == 1


def test_private_task_source(tmp_path, monkeypatch):
    private = tmp_path / "private"
    monkeypatch.setenv("ATLAS_EVAL_TASK_ROOT", str(private))
    assert tasks.path("A01").parent == tasks.ROOT
    task = private / "private1"
    (task / "workspace").mkdir(parents=True)
    (task / "workspace" / "seed.txt").write_text("input")
    (task / "task.yaml").write_text("prompt: text\nallowed: [out.txt]\nchecks: [one]\n")
    (task / "check.py").write_text("checks={'one':True}")
    t = tasks.prepare("private1", tmp_path / "input")
    assert t.problem == "private1" and not (tmp_path / "input" / "check.py").exists()
    exp = Experiment(
        name="demo",
        agents=[Agent(kind="noop", name="noop")],
        tasks=["private1"],
        verifier="trusted",
    )
    with pytest.raises(ValueError, match="Docker"):
        engine.execute(exp, tmp_path)
