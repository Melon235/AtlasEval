from pathlib import Path

import pytest

from atlaseval.config import load
from atlaseval.domain import Agent, Experiment, PairedStudy
from atlaseval.engine import execute, plan
from atlaseval.storage import read_json


def test_planner_has_balanced_cells_and_one_factor_at_a_time():
    exp = load(Path("configs/planner.yaml"))
    assert len({(s.agent, s.task) for s in plan(exp)}) == 25
    assert len({a.limits for a in exp.agents}) == 1
    assert exp.gateway.thinking == "enabled" and exp.gateway.reasoning_effort == "high"
    assert {a.name: a.options for a in exp.agents if a.mode == "planned_dag"} == {
        "dag": {},
        "hint": {"read_only_hint": True},
        "repair": {"planner_repairs": 1},
    }


@pytest.mark.parametrize(
    "opts",
    [
        {"planner_repairs": True},
        {"planner_repairs": 2},
        {"planner_repairs": -1},
        {"read_only_hint": "yes"},
        {"read_only_hint": 1},
        {"graph_coding_max_turns": True},
        {"graph_coding_max_turns": 3},
        {"graph_coding_max_turns": 21},
        {"graph_coding_max_turns": "12"},
        {"graph_turn_closeout": 1},
        {"fixed_graph": "unknown"},
        {"fixed_graph": "read_write", "planner_repairs": 1},
        {"fixed_graph": "read_write_review", "read_only_hint": True},
        {"graph_reader_brief": 1},
        {"graph_reader_elastic": "false"},
        {"workers": 1},
        {"timeout": 99},
    ],
)
def test_invalid_options(opts):
    with pytest.raises(ValueError):
        Agent(name="dag", kind="atlas", mode="planned_dag", options=opts)


def test_coding_limit_and_closeout_are_independent_planned_dag_controls():
    def arm(**options):
        return Agent(name="dag", kind="atlas", mode="planned_dag", options=options)

    assert PairedStudy.factor(arm(), arm(graph_coding_max_turns=8)) == "graph_coding_max_turns"
    assert PairedStudy.factor(arm(), arm(graph_turn_closeout=False)) == "graph_turn_closeout"
    with pytest.raises(ValueError):
        PairedStudy.factor(arm(), arm(graph_coding_max_turns=8, graph_turn_closeout=False))
    with pytest.raises(ValueError):
        PairedStudy.factor(arm(), arm(graph_coding_max_turns=12))
    with pytest.raises(ValueError):
        Agent(
            name="main", kind="atlas", mode="main_dynamic", options={"graph_coding_max_turns": 12}
        )


def test_new_problem_oracles(tmp_path):
    exp = Experiment(
        name="oracle",
        tasks=["H01", "H02"],
        verifier="trusted",
        agents=[Agent(name=n, kind=n) for n in ("reference", "partial", "noop")],
    )
    root = execute(exp, tmp_path)
    for slot in plan(exp):
        grade = read_json(root / "trials" / slot.id / "grade.json")
        assert grade["verdict"] == ("pass" if slot.agent == "reference" else "fail")
        if slot.agent == "partial":
            assert any(grade["checks"].values())
