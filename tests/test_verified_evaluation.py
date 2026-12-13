import subprocess

import pytest
import yaml
from typer.testing import CliRunner

from atlaseval import engine, sources
from atlaseval.cli import app
from atlaseval.domain import Agent, Experiment
from atlaseval.evidence import verify
from atlaseval.experiments import compare
from atlaseval.storage import read_json, write_json


def git(repo, *args):
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.org",
            "-c",
            "commit.gpgSign=false",
            *args,
        ],
        text=True,
    ).strip()


@pytest.fixture
def study_config(tmp_path, monkeypatch):
    repo = tmp_path / "repo with spaces"
    repo.mkdir()
    git(repo, "init", "-q")
    monkeypatch.setenv("LOCAL_AGENT_REPO", str(repo))
    agents = []
    for name, answer in [("base", "no"), ("next", "yes")]:
        (repo / "agent.py").write_text(
            "from pathlib import Path\nimport json\n"
            "p=Path(__file__).with_name('one-run')\nassert not p.exists()\n"
            "p.write_text('must not leak')\n"
            f"print(json.dumps(dict(answer='{answer}')))\n"
        )
        git(repo, "add", "agent.py")
        git(repo, "commit", "-qm", name)
        agents.append(
            dict(
                name=name,
                kind="command",
                command=["{python}", "{source}/agent.py"],
                source=dict(repo_env="LOCAL_AGENT_REPO", commit=git(repo, "rev-parse", "HEAD")),
            )
        )
    (repo / "agent.py").write_text("raise RuntimeError('dirty checkout must not be used')")
    return dict(
        name="ab",
        agents=agents,
        verifier="trusted",
        jobs=3,
        repetitions=2,
        cases={
            k: dict(prompt="Return yes " + k, assertions=dict(answer=dict(expected="yes")))
            for k in ("dev", "held")
        },
        tasks=["dev", "held"],
        study=dict(baseline="base", candidates=["next"], holdout_tasks=["held"]),
    )


def test_git_pipeline_does_not_use_checkout_or_share_scratch(tmp_path, study_config):
    cfg = tmp_path / "study.yaml"
    cfg.write_text(yaml.safe_dump(study_config))
    out = tmp_path / "runs"
    before = git(tmp_path / "repo with spaces", "status", "--porcelain")
    runner = CliRunner()
    args = ["evaluate", str(cfg), "--out", str(out)]
    assert runner.invoke(app, args).exit_code == 2 and not out.exists()
    result = runner.invoke(app, args + ["--allow-command"])
    assert result.exit_code == 0, result.output
    (root,) = out.iterdir()
    data = read_json(root / "evaluation.json")
    (decision,) = data["decisions"]
    assert data["verified"] == 8 and data["regrade_verified"] and data["review"] == "exported"
    assert decision["factor"] == "source.commit" and decision["held_out_delta"] == 1
    assert decision["state"] == "limited_transfer" and not data["auto_apply"]
    assert all((root / p).is_file() for p in data["links"].values())
    assert decision["commits"]["next"] in (root / "evaluation.json").read_text()
    assert data["links"]["reliability"] == "reliability/report.html"
    rel = read_json(root / "reliability/summary.json")["comparisons"][0]
    assert rel["candidate_identity"]["version"] == decision["commits"]["next"]
    assert rel["overall"]["delta"] == decision["delta"]
    assert (
        runner.invoke(
            app,
            [
                "reliability",
                str(root),
                "--verify",
                str(root / "reliability"),
                "--summary-sha256",
                data["reliability_sha256"],
            ],
        ).exit_code
        == 0
    )
    (rev,) = (root / "regrades").iterdir()
    assert runner.invoke(app, ["verify", str(root), "--regrade", str(rev)]).exit_code == 0
    m, _, gs = verify(root, rev)
    assert (
        m["identities"]["base"]["source"]["source_sha256"]
        != m["identities"]["next"]["source"]["source_sha256"]
    )
    assert all((g.verdict == "pass") == (g.receipt.slot.agent == "next") for g in gs)
    assert git(tmp_path / "repo with spaces", "status", "--porcelain") == before
    assert "dirty checkout" in (tmp_path / "repo with spaces/agent.py").read_text()


def test_git_pipeline_detects_regression(tmp_path, study_config):
    a, b = study_config["agents"]
    a["source"], b["source"] = b["source"], a["source"]
    cfg = tmp_path / "test.yaml"
    cfg.write_text(yaml.safe_dump(study_config))
    result = CliRunner().invoke(
        app,
        ["evaluate", str(cfg), "--out", str(tmp_path), "--allow-command", "--fail-on-regression"],
    )
    assert result.exit_code == 1 and "regression" in result.output


@pytest.mark.parametrize("change", ["repo", "mixed", "same", "traversal", "branch", "backend"])
def test_git_factor_restrictions(study_config, change):
    a, b = study_config["agents"]
    if change == "repo":
        b["source"]["repo_env"] = "OTHER"
    elif change == "mixed":
        b["options"] = {"flag": True}
    elif change == "same":
        b["source"] = a["source"]
    elif change == "traversal":
        b["command"][1] = "{source}/../other.py"
    elif change == "branch":
        b["source"]["commit"] = "main"
    else:
        b.update(kind="noop", command=[])
    with pytest.raises(ValueError):
        Experiment.model_validate(study_config)


def test_git_rejects_changed_dependencies_and_links(tmp_path, study_config):
    repo = tmp_path / "repo with spaces"
    (repo / "uv.lock").write_text("different")
    git(repo, "add", "uv.lock")
    git(repo, "commit", "-qm", "deps")
    study_config["agents"][1]["source"]["commit"] = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="dependency locks"):
        sources.prepare(Experiment.model_validate(study_config), True)
    (repo / "sym").symlink_to("agent.py")
    git(repo, "add", "sym")
    git(repo, "commit", "-qm", "link")
    study_config["agents"][1]["source"]["commit"] = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="symlinks"):
        sources.prepare(Experiment.model_validate(study_config), True)


@pytest.mark.parametrize(
    "tamper",
    ["grade", "receipt", "input", "submission", "manifest", "seal", "paired", "trace", "events"],
)
def test_compare_strict_integrity(tmp_path, tamper):
    exp = Experiment(
        name="x", agents=[Agent(name="same", kind="reference")], tasks=["A03"], verifier="trusted"
    )
    left, right = [engine.execute(exp, tmp_path) for _ in range(2)]
    assert compare(left, right)["same"]["pass_at_1"] == 0
    trial = right / "trials/t00001"
    if tamper == "input":
        (right / "inputs/A03/x").write_text("changed")
    elif tamper == "submission":
        (trial / "submission/x").write_text("added after scoring")
    elif tamper == "manifest":
        m = read_json(right / "manifest.json")
        m["engine_digest"] = "fake"
        write_json(right / "manifest.json", m)
    elif tamper == "seal":
        (right / "seal.json").unlink()
    elif tamper in {"trace", "events"}:
        target = trial / "trace.jsonl" if tamper == "trace" else right / "events.jsonl"
        target.write_text("changed")
    elif tamper == "paired":
        g = read_json(trial / "grade.json")
        g["receipt"]["duration_ms"] += 1
        write_json(trial / "grade.json", g)
        write_json(trial / "receipt.json", g["receipt"])
    else:
        p = trial / (tamper + ".json")
        obj = read_json(p)
        obj["verdict" if tamper == "grade" else "note"] = "fail"
        write_json(p, obj)
    with pytest.raises(ValueError):
        compare(left, right)
    assert CliRunner().invoke(app, ["verify", str(right)]).exit_code == 2


def test_no_silent_same_label_join(tmp_path):
    def run(kind):
        return engine.execute(
            Experiment(
                name="x", agents=[Agent(name="same", kind=kind)], tasks=["A03"], verifier="trusted"
            ),
            tmp_path,
        )

    with pytest.raises(ValueError, match="incompatible"):
        compare(run("noop"), run("reference"))


def test_custom_check_order_and_default_tolerance_are_stable(tmp_path):
    exp = Experiment.model_validate(
        dict(
            name="probe",
            agents=[dict(kind="noop", name="noop")],
            verifier="trusted",
            tasks=["case"],
            cases={
                "case": dict(
                    prompt="Answer",
                    assertions={"z": {"expected": "yes"}, "a": {"expected": "no", "tolerance": 0}},
                )
            },
        )
    )
    root = engine.execute(exp, tmp_path)
    revision = engine.regrade(root, trust_local=True)
    _, _, grades = verify(root, revision)
    assert grades[0].reason == "failed: a, z"


def test_json_handoff_counts_require_host_observations():
    from atlaseval.adapters.atlas_diagnostics import handoff_counts

    assert handoff_counts({"execution": {"n": {}}}) is None
    assert (
        handoff_counts(
            {"execution": {"n": {"json_handoff": {"attempted": False, "status": "corrected"}}}}
        )
        is None
    )
    signals = [
        None,
        {"status": "not_needed", "attempted": False},
        {"status": "corrected", "attempted": True},
        {"status": "payload_changed", "attempted": True},
    ]
    result = handoff_counts(
        {"execution": {str(i): {"json_handoff": v} for i, v in enumerate(signals)}}
    )
    assert result == dict(checked=3, attempted=2, corrected=1)


def test_regression_gate_rejects_model_drift(tmp_path, monkeypatch):
    from atlaseval.domain import Telemetry
    from atlaseval.ports import Response

    exp = Experiment(
        name="x", agents=[Agent(name="same", kind="noop")], tasks=["A03"], verifier="trusted"
    )

    def run(label):
        monkeypatch.setitem(
            engine.BACKENDS,
            "fixture",
            lambda req: Response(req.workspace, telemetry=Telemetry(returned_models=[label])),
        )
        return engine.execute(exp, tmp_path)

    with pytest.raises(ValueError, match="model identities"):
        compare(run("foo"), run("bar"))
