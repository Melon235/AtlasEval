"""Hand-computable matrices, real sealed runs, and native τ² receipts."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval import engine
from atlaseval.cli import app
from atlaseval.domain import Agent, Experiment
from atlaseval.reliability.inputs import Batch, Trial
from atlaseval.reliability.statistics import compare, sign_test
from atlaseval.storage import read_json, write_json

FIX = Path(__file__).resolve().parents[1] / "configs/benchmarks"


def batch(values, **extra):
    arms = {"base": [[0] * len(row) for row in values], "candidate": values, **extra}
    tasks = {
        str(i): dict(
            problem=str(i),
            cluster=str(i),
            input_sha256=str(i),
            difficulty="hard",
            capability="coding",
            split="all",
        )
        for i in range(len(values))
    }
    agents = {
        name: dict(identity_sha256=name, receipt_sha256=name, conditions_sha256="fixed")
        for name in arms
    }
    rows = [
        Trial(f"{name}-{k}-{i}", name, str(k), i, x, "missing" if x is None else "ok")
        for name, scores in arms.items()
        for k, group in enumerate(scores)
        for i, x in enumerate(group, 1)
    ]
    return Batch(
        dict(
            suite="demo",
            kind="sealed",
            metric="score",
            samples=len(values[0]),
            selection_sha256="tasks",
            controls_sha256="fixed",
            model=None,
            simulated=True,
        ),
        tasks,
        agents,
        rows,
    )


@pytest.mark.parametrize(
    "w,losses,p",
    [(6, 0, 1 / 32), (0, 6, 1 / 32), (5, 1, 14 / 64), (0, 0, None), (1, 0, 1), (4, 4, 1)],
)
def test_exact_sign_test(w, losses, p):
    assert sign_test(w, losses) == p


def test_holm_counts_the_entire_family_including_untestable_pairs():
    inputs = batch([[1, 1]] * 6, identical=[[0, 0]] * 6)
    summary, _ = compare(inputs)
    p, q = summary["comparisons"]
    assert p["p_sign"] == 1 / 32 and p["p_holm"] == 1 / 16 and p["significant"] is False
    assert p["constant_delta"] and p["ci95"] is None
    assert q["p_sign"] is q["p_holm"] is q["significant"] is None
    assert compare(inputs, candidates=["candidate"])[0]["comparisons"][0]["significant"]


def test_bootstrap_and_repeat_stability_use_problem_units():
    b = batch([[0, 1], [1, 1], [1, 1], [1, 1], [1, 1], [1, 1], [0, 0]])
    b.tasks["6"]["problem"] = "5"
    p = compare(b)[0]["comparisons"][0]
    assert p["overall"]["paired"] == 6 and p["wins"] == 6
    assert p["problems"]["5"]["delta"] == 0.5 and p["overall"]["delta"] == pytest.approx(5 / 6)
    assert p["p_sign"] == 1 / 32 and p["ci95"][0] < 5 / 6 < p["ci95"][1]
    assert p["overall"]["candidate"]["repeat_gap"] == pytest.approx(1 / 7)
    assert p["overall"]["candidate"]["variable_tasks"] == 1
    assert p["overall"]["candidate"]["any_full_rate"] == pytest.approx(6 / 7)
    assert p["overall"]["candidate"]["all_full_rate"] == pytest.approx(5 / 7)
    b.trials.reverse()
    assert compare(b)[0]["comparisons"][0] == p


def test_partial_variant_excludes_problem_without_fabricating_zero():
    b = batch([[1, None], [1, 1]] + [[0, 0]] * 6)
    b.tasks["1"]["problem"] = "0"
    s = compare(b)[0]
    p = s["comparisons"][0]
    assert p["excluded"] == ["0"] and not s["complete"]
    assert p["tasks"]["0"]["candidate"]["missing"] == {"missing": 1}
    assert p["overall"]["candidate"]["coverage"] == 15 / 16
    assert p["overall"]["delta"] == 0 and p["overall"]["paired"] == 6
    assert p["ci95"] is p["p_sign"] is None and "incomplete" in p["inference_blocked"]
    assert compare(batch([[None, None]]))[0]["comparisons"][0]["overall"]["delta"] is None


@pytest.mark.parametrize("key", ["cluster", "input_sha256"])
def test_related_problems_block_inference(key):
    b = batch([[1, 1]] * 7 + [[0, 1]])
    b.tasks["0"][key] = "1"
    s = compare(b)[0]
    assert s["shared_problems"] == [["0", "1"]]
    p = s["comparisons"][0]
    assert p["p_sign"] is p["ci95"] is None and p["wins"] == 8
    assert p["inference_blocked"] == ["shared_inputs_or_templates"]


def test_single_sample_and_bad_repeats():
    b = batch([[1]] * 10)
    assert compare(b)[0]["comparisons"][0]["inference_blocked"] == ["single_sample"]
    b.trials.append(b.trials[-1])
    with pytest.raises(ValueError, match="repeat"):
        compare(b)


def test_agent_controls_and_model_evidence():
    b = batch([[1, 1]] * 8)
    b.source.update(model="model", simulated=False)
    assert "unverified_model" in compare(b)[0]["comparisons"][0]["inference_blocked"]
    b.agents["base"]["models_sha256"] = "a"
    b.agents["candidate"]["models_sha256"] = "b"
    with pytest.raises(ValueError, match="models differ"):
        compare(b)
    b.agents["candidate"]["conditions_sha256"] = "drift"
    with pytest.raises(ValueError, match="conditions"):
        compare(b)


def invoke(*args, expected=0):
    res = CliRunner().invoke(app, list(map(str, args)))
    assert res.exit_code == expected, (res.stdout, res.stderr, res.exception)
    return json.loads(res.stdout) if res.stdout else res.stderr


def test_cross_run_regression_gate_rebuild_and_seal(tmp_path):
    exp = Experiment(
        name="stable",
        agents=[Agent(name="code", kind="reference")],
        repetitions=2,
        tasks=["A03"],
        verifier="trusted",
    )
    before = engine.execute(exp, tmp_path)
    after = engine.execute(
        exp.model_copy(update={"agents": [Agent(name="code", kind="noop")]}), tmp_path
    )
    out = tmp_path / "report"
    args = ["reliability", before, "--against", after]
    info = invoke(*args, "--out", out, "--fail-on-regression", expected=1)
    assert info["has_regression"] and info["complete"]
    p = read_json(out / "summary.json")["comparisons"][0]
    assert p["regressions"] == ["A03"] and p["overall"]["delta"] == -1
    assert p["baseline_identity"] != p["candidate_identity"]
    assert not json.loads((out / "knowledge.jsonl").read_text())["auto_apply"]
    assert invoke(*args, "--verify", out, "--summary-sha256", info["summary_sha256"]) == info
    assert "pinned" in invoke(*args, "--verify", out, "--summary-sha256", "0" * 64, expected=2)
    assert "same receipt" in invoke(
        "reliability", before, "--against", before, "--out", tmp_path / "dup", expected=2
    )
    (out / "report.html").write_text("tampered")
    assert "changed" in invoke(*args, "--verify", out, expected=2)
    grade = next(after.glob("trials/*/grade.json"))
    write_json(grade, dict(read_json(grade), reason="tampered"))
    assert "changed" in invoke(*args, "--out", tmp_path / "tampered", expected=2)


@pytest.mark.parametrize(
    "key", ["controls_sha256", "selection_sha256", "samples", "metric", "kind"]
)
def test_incompatible_versions_blocked(key):
    b = batch([[1, 1]])
    other = replace(b, source={**b.source, key: "different"})
    with pytest.raises(ValueError, match=key):
        compare(b, against=other)


def test_native_import_labels_coverage_gate_and_privacy(tmp_path):
    source = FIX / "retail"
    pack = tmp_path / "pack"
    invoke(
        "benchmark",
        "prepare",
        "tau2-bench",
        source,
        "--domain",
        "retail",
        "--samples",
        "3",
        "--revision",
        "synthetic-1",
        "--fixture",
        "--out",
        pack,
    )
    labels = FIX / "retail-labels.json"
    args = [
        "reliability",
        "--source",
        source,
        "--pack",
        pack,
        "--result",
        f"alpha={FIX}/results/alpha.json",
    ]
    args += ["--result", f"beta={FIX}/results/beta.json"]
    out = tmp_path / "results"
    flags = ["--labels", labels]
    info = invoke(*args, *flags, "--out", out, "--fail-on-regression", expected=1)
    assert invoke(*args, *flags, "--verify", out) == info
    p = read_json(out / "summary.json")["comparisons"][0]
    assert p["overall"]["delta"] == pytest.approx(1 / 12) and p["regressions"] == ["case-00001"]
    assert p["gains"] == ["case-00002"] and p["overall"]["candidate"]["variable_rate"] == 0.5
    assert p["overall"]["baseline"]["repeat_gap"] == pytest.approx(1 / 3)
    assert {r["label"] for r in p["strata"]} == {"easy", "hard", "lookup", "returns", "test"}
    assert "demo-order" not in "".join(f.read_text() for f in out.iterdir())
    bad = tmp_path / "bad.json"
    write_json(bad, dict(read_json(labels), manifest_sha256="0" * 64))
    assert "labels" in invoke(*args, "--labels", bad, "--out", tmp_path / "bad", expected=2)
    write_json(bad, dict(read_json(labels), tasks={"private": {"difficulty": "hard"}}))
    assert "labels" in invoke(*args, "--labels", bad, "--out", tmp_path / "bad", expected=2)
    filtered = read_json(FIX / "results/beta.json")
    filtered["simulations"].pop()
    write_json(tmp_path / "partial.json", filtered)
    partial = invoke(
        *args[:-1],
        f"beta={tmp_path}/partial.json",
        "--require-complete",
        "--out",
        tmp_path / "incomplete",
        expected=1,
    )
    assert not partial["complete"]
