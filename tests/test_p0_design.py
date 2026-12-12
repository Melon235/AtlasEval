"""Sanity-check the proposed study before adapters or private cases exist."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from atlaseval.config import load
from atlaseval.engine import plan

DESIGN = yaml.safe_load(Path("docs/p0-study.yaml").read_text())
PREVIOUS = load(Path("configs/planner.yaml"))


def test_design_cannot_be_launched_as_an_experiment():
    with pytest.raises(ValidationError):
        load(Path("docs/p0-study.yaml"))


def test_p0_changes_only_the_writer_instruction():
    assert DESIGN["stage"] == "design" and DESIGN["live"] is False
    arms = DESIGN["arms"]
    comparison = DESIGN["comparison"]
    assert comparison["descriptive_only"] == ["direct"]
    assert arms["direct"] == {"mode": "main_direct", "options": {}}
    base, candidate = (arms[comparison[k]] for k in ("baseline", "candidate"))
    assert base["mode"] == candidate["mode"] == "planned_dag"
    assert comparison["factor"] == "writer_read_hint"
    assert base["options"] == dict(read_only_hint=True, planner_repairs=0, writer_read_hint=False)
    assert candidate["options"] == {**base["options"], "writer_read_hint": True}
    assert "workspace_intent.read_paths" in comparison["planner_suffix"]
    fixed = DESIGN["controls"]
    assert fixed["limits"] == PREVIOUS.agents[0].limits.model_dump(exclude_none=True)
    assert fixed["model"] == PREVIOUS.model
    assert fixed["verifier"] == PREVIOUS.verifier == "docker"
    for key in ("thinking", "reasoning_effort", "max_output", "token_estimator"):
        assert fixed[key] == getattr(PREVIOUS.gateway, key)


def test_p0_schedule_only_counts_independent_slots():
    groups = DESIGN["tasks"]
    assert groups["development"] == PREVIOUS.tasks
    assert {k: len(v) for k, v in groups["holdout"].items()} == {
        "edit_one": 5,
        "edit_two": 5,
        "create_one": 5,
    }
    held = [tid for group in groups["holdout"].values() for tid in group]
    tasks = groups["development"] + held
    assert len(tasks) == len({t.removesuffix("-noise") for t in tasks}) == 20
    cfg = DESIGN["schedule"]
    # Only use the engine's pure scheduler. Do not construct or run an Experiment.
    schedule = SimpleNamespace(
        tasks=tasks,
        agents=[SimpleNamespace(name=a) for a in DESIGN["arms"]],
        repetitions=cfg["repetitions"],
        seed=cfg["seed"],
    )
    slots = plan(schedule)
    assert len(slots) == cfg["expected_trials"] == 180
    cells = {(s.task, s.agent, s.repeat) for s in slots}
    assert cells == {
        (t, a, r) for t in tasks for a in ("direct", "hint", "writer") for r in (1, 2, 3)
    }
    assert (
        sum(t in held and a == "writer" for t, a, _ in cells) == cfg["expected_holdout_pairs"] == 45
    )
    assert DESIGN["decision"]["auto_apply"] is False
    assert DESIGN["decision"]["require_manual_review"] is True
