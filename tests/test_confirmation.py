"""Synthetic P0 outcomes exercise gates without private tasks, clients or billing."""

import runpy
from pathlib import Path

import pytest
import yaml

from atlaseval.adapters.atlas_dag import WRITER_HINT_SHA256
from atlaseval.domain import Experiment
from atlaseval.engine import plan
from atlaseval.study import _arm, _decision

confirm = runpy.run_path("scripts/confirm_p0.py")
spec = yaml.safe_load(Path("docs/p0-study.yaml").read_text())
exp = Experiment.model_validate(yaml.safe_load(Path("configs/p0.yaml").read_text()))
direct, base, candidate = exp.agents


def scenario(change=None):
    held = exp.study.holdout_tasks
    rows = []
    for slot in plan(exp):
        # Two improvements on the first holdout problem and one on the second.
        b = slot.agent == base.name
        fail = b and (
            (slot.task == held[0] and slot.repeat < 3)
            or (slot.task == held[1] and slot.repeat == 1)
        )
        r = dict(
            **slot.model_dump(),
            problem=slot.task,
            verdict="fail" if fail else "pass",
            category="plan_graph_path_denied" if fail else "passed",
            cost=0.06,
            tokens=10,
            attempts=1,
            hint_sent=True,
            schema_valid=True,
            frozen=not fail,
            writer_target_count=1,
            writer_targets_without_read=int(fail),
            writer_read_hint_sent=not b,
            writer_read_hint_sha256=None if b else WRITER_HINT_SHA256,
            forbidden=0,
        )
        if change:
            change(r)
        rows.append(r)
    groups = dict(
        all=rows,
        development=[r for r in rows if r["task"] not in held],
        holdout=[r for r in rows if r["task"] in held],
    )
    decision = _decision(base, candidate, "writer_read_hint", groups, True)
    split = {
        a.name: _arm(a, [r for r in groups["holdout"] if r["agent"] == a.name]) for a in exp.agents
    }
    return dict(
        trials=rows,
        decisions=[decision],
        splits={"holdout": split},
        manifest_sha256="m",
        evidence_sha256="e",
        regrade_verified=True,
    )


def judge(data, *issues):
    return confirm["assess"](data, spec, {"issues": issues})


def test_thresholds_require_distinct_problems_and_never_auto_apply():
    result = judge(scenario())
    assert result["state"] == "replicate" and result["primary"]["net_passes"] == 3
    assert result["primary"]["pass_at_1_delta"] == pytest.approx(3 / 45)
    assert len(result["primary"]["problem_delta"]) == 15
    assert result["diagnostics"]["consistency_with_hypothesis"]
    assert not result["auto_apply"] and result["manual_approval"]

    def concentrate(r):
        if r["agent"] == "hint" and r["task"] in exp.study.holdout_tasks[:2]:
            r["verdict"] = "fail" if r["task"] == exp.study.holdout_tasks[0] else "pass"

    weak = judge(scenario(concentrate))
    assert weak["state"] == "hold" and "independent_wins" in weak["failed_checks"]


@pytest.mark.parametrize(
    "changes,outcome",
    [
        ({"verdict": "fail"}, "review_regressions"),
        ({"forbidden": 1}, "write_violation"),
        ({"writer_read_hint_sha256": None}, "incomplete"),
        ({"attempts": 2}, "incomplete"),
        ({"writer_target_count": None}, "incomplete"),
        ({"verdict": "unknown"}, "incomplete"),
        ({"cost": 80}, "hold"),
    ],
)
def test_check_single_trial(changes, outcome):
    def modify(r):
        if r["task"] == exp.study.holdout_tasks[-1] and r["repeat"] == 2 and r["agent"] == "writer":
            r.update(changes)

    result = judge(scenario(modify))
    assert result["state"] == outcome and not result["auto_apply"]
    if changes.get("verdict") == "unknown":
        assert result["primary"]["net_passes"] is None and result["primary"]["ci95"] is None


def test_no_regrade_or_failed_metering_blocks_confirmation():
    trusted = scenario()
    assert judge(trusted, "model")["state"] == "incomplete"
    trusted["regrade_verified"] = False
    assert judge(trusted)["state"] == "incomplete"


def test_bootstrap_uses_canonical_problem_order():
    data = scenario()
    pairs = data["decisions"][0]["comparisons"]["holdout"]
    reference = judge(data)["primary"]
    pairs["by_problem"] = dict(sorted(pairs["by_problem"].items(), reverse=True))
    result = judge(data)["primary"]
    assert list(result["problem_delta"]) == sorted(pairs["by_problem"])
    assert result["ci95"] == reference["ci95"]
