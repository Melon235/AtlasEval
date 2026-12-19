"""Sealed and excerpt-only evidence, immutable conflict diagnostics, controlled regressions."""

import json

import pytest
from typer.testing import CliRunner

from atlaseval import engine
from atlaseval.calibration import audit, regression
from atlaseval.cli import app
from atlaseval.domain import Agent, Experiment
from atlaseval.external.protocol import jsonl
from atlaseval.reliability import judge
from atlaseval.storage import read_json, sha, write_json


def cli(*args, code=0):
    r = CliRunner().invoke(app, ["calibration", *map(str, args)])
    assert r.exit_code == code, (r.exception, r.output)
    return json.loads(r.stdout) if r.stdout else {}


def snapshot(root):
    return {p: sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def sealed(tmp_path):
    run = engine.execute(
        Experiment(
            name="audit",
            tasks=["A03"],
            verifier="trusted",
            repetitions=3,
            agents=[
                Agent(name="secret_one", kind="reference"),
                Agent(name="secret_two", kind="partial"),
            ],
        ),
        tmp_path,
    )
    _, request, refs = judge.packet(run)
    assert len(request["items"]) == 1
    votes = tmp_path / "votes.json"
    write_json(
        votes,
        dict(
            model="fixture",
            evidence_sha256=request["evidence_sha256"],
            judgments=[dict(id=request["items"][0]["id"], verdict="pass", p_pass=0.9)],
        ),
    )
    report = tmp_path / "judge"
    judge.run(run, out=report, response=votes)
    trial = next(r["trial"] for r in refs if r["truth"] == "fail")
    return run, report, trial


def test_native_conflicting_targets_read_only(sealed, tmp_path):
    run, folder, trial = sealed
    before = snapshot(tmp_path)
    out = tmp_path / "audit"
    args = ["audit", folder, "--run", run]
    result = cli(*args, "--out", out)
    assert result["affected_trials"] == 6
    s = read_json(out / "summary.json")
    assert s["problems"] == s["visible_items"] == 1
    assert s["unavoidable_if_all_voted"] == 3 and s["conflicts"][0]["counts"] == {
        "pass": 3,
        "fail": 3,
    }
    assert s["by_reference"]["fail"]["distinct_voted"] == 1 and s["source_verified"]
    row = next(
        r
        for r in map(json.loads, (out / "trials.jsonl").read_bytes().splitlines())
        if r["trial"] == trial
    )
    assert (row["content"], row["process"], row["end_to_end"], row["out_of_scope_files"]) == (
        "pass",
        "fail",
        "fail",
        1,
    )
    for p in out.iterdir():
        assert not any(
            s in p.read_bytes()
            for s in (b"secret_one", b"secret_two", b"events.jsonl", b"output/report.json")
        )
    assert cli(*args, "--verify", out, "--summary-sha256", result["summary_sha256"])["verified"]
    cli(*args, "--out", out, code=2)
    cli(*args, "--verify", out, "--summary-sha256", "0" * 64, code=2)
    cli(*args, "--verify", out, "--judge-sha256", "1" * 64, code=2)
    assert all(sha(p.read_bytes()) == d for p, d in before.items())
    (out / "report.html").write_text("changed")
    cli(*args, "--verify", out, code=2)
    (folder / "request.json").write_text("{}")
    cli(*args, "--out", tmp_path / "corrupt", code=2)
    assert not (tmp_path / "corrupt").exists()


def excerpt(path, rows):
    write_json(
        path / "summary.json",
        dict(
            schema="atlaseval.judge-calibration.v1",
            evidence_sha256="d" * 64,
            overall=judge.metrics(rows),
            unique_items=len({r["id"] for r in rows if r["id"]}),
        ),
    )
    (path / "decisions.jsonl").write_bytes(jsonl(rows))


def test_excerpt_missing_class_and_unknown(tmp_path):
    rows = [
        dict(
            trial=f"t{i:02d}",
            id=None if i < 17 else f"J{i % 25:06d}",
            truth="fail" if i < 17 else "pass",
            vote=None if i < 17 else "pass",
            p_pass=None if i < 17 else 0.8,
        )
        for i in range(45)
    ]
    excerpt(tmp_path, rows)
    with pytest.raises(ValueError, match="--run"):
        audit.analyze(tmp_path)
    s, t = audit.analyze(tmp_path, excerpt=True)
    assert not s["source_verified"] and s["problems"] is None and s["visible_items"] == 25
    assert s["overall"]["agreement"] == 1 and s["overall"]["coverage"] == 28 / 45
    assert s["by_reference"]["fail"]["no_input"] == 17
    assert s["overall"]["false_accept_rate"] is None and "no_voted_negatives" in s["warnings"]
    assert all(r["process"] == r["content"] == "unknown" for r in t)
    rows = [
        dict(trial="a", truth="unknown", vote="pass", id="J000002", p_pass=0.5),
        dict(trial="b", truth="fail", vote="abstain", id="J000001", p_pass=None),
    ]
    excerpt(tmp_path, rows)
    s, _ = audit.analyze(tmp_path, excerpt=True)
    assert s["overall"]["agreement"] is None and s["overall"]["coverage"] == 0
    assert s["by_reference"]["unknown"]["voted"] == s["by_reference"]["fail"]["abstain"] == 1
    assert "unknown_reference" in s["warnings"] and not s["conflicts"]


@pytest.mark.parametrize(
    "change",
    [
        dict(trial="a"),
        dict(vote="fail"),
        dict(vote=None, p_pass=None),
        dict(id=None),
        dict(truth="unexpected"),
        dict(p_pass=True),
        dict(p_pass=0.7),
    ],
)
def test_bad_excerpt_rejected(tmp_path, change):
    row = dict(trial="a", truth="pass", id="J000005", vote="pass", p_pass=0.8)
    excerpt(tmp_path, [row, dict(row, trial="b")])
    (tmp_path / "decisions.jsonl").write_bytes(jsonl([row, dict(row, trial="b") | change]))
    with pytest.raises(ValueError):
        audit.analyze(tmp_path, excerpt=True)


def test_regression_controls_and_optional_check(tmp_path):
    out = tmp_path / "cases"
    result = cli("regress", "--out", out)
    assert result["controls"] == result["matching"] == 9
    assert result["outcomes"] == {"pass": 3, "fail": 3, "unknown": 3}
    assert cli("regress", "--verify", out)["verified"]
    cases = list(map(json.loads, (out / "cases.jsonl").read_bytes().splitlines()))
    controls = cases[0]["controls"]
    assert len({r["body"] for r in controls}) == 1
    assert controls[0]["before"] != controls[1]["after"] and controls[2]["after"] is None
    f = tmp_path / "inputs.json"
    write_json(
        f,
        [
            dict(family="empty_body", body=None),
            dict(family="source_mismatch", original="01", body="1"),
        ],
    )
    result = cli(
        "regress", "--observations", f, "--out", tmp_path / "check", "--require-pass", code=1
    )
    assert result["observed_outcomes"] == {"fail": 1, "unknown": 1}
    assert (
        regression.evaluate(regression.Observation.model_validate(dict(controls[1], body=None)))[
            "end_to_end"
        ]
        == "fail"
    )


def test_candidates_approval_identity_and_dedup(sealed, tmp_path):
    root, _, trial = sealed
    c = tmp_path / "proposal"
    cli("propose", root, "--trial", trial, "--template", "protected_input", "--out", c)
    raw = (c / "candidate.json").read_text()
    assert "secret_two" not in raw and "events.jsonl" not in raw and "observed_scope" in raw
    signed = read_json(c / "approval.template.json")
    path = tmp_path / "review.json"
    args = ["regress", "--run", root, "--candidate", c, "--candidate", c, "--approval", path]
    for approval in [
        signed,
        dict(signed, reviewer="QA", approved=True),
        dict(signed, reviewer="QA", approved=True, sanitized=True, candidate_sha256="0" * 64),
    ]:
        write_json(path, approval)
        cli(*args, "--out", tmp_path / "denied", code=2)
        assert not (tmp_path / "denied").exists()
    write_json(path, dict(signed, reviewer="QA", approved=True, sanitized=True))
    result = cli(*args, "--out", tmp_path / "accepted")
    assert result["duplicates"] == result["cases"] == result["source_count"] == 1
    assert result["matching"] == 3
    (c / "candidate.json").write_text(raw.replace("observed_scope", "analogous_synthetic"))
    cli(*args, "--verify", tmp_path / "accepted", code=2)


def test_diagnostic_telemetry_compatibility_remains_strict():
    # A Cloud control run can carry these newer optional fields even on fixture trials.
    from atlaseval.domain import Span, Telemetry

    telemetry = Telemetry.model_validate(dict(fixed_graph=None, fixed_graph_sha256=None))
    span = Span.model_validate(dict(kind="agent", name="control", effective_max_tokens=None))
    assert telemetry == Telemetry() and span == Span(kind="agent", name="control")
    assert Span(kind="model", name="vote", effective_max_tokens=32).effective_max_tokens == 32
    with pytest.raises(ValueError):
        Span(kind="model", name="vote", effective_max_tokens=True)
    with pytest.raises(ValueError):
        Telemetry(fixed_graph_sha256="invalid")
    with pytest.raises(ValueError):
        Telemetry(unrecognized_signal=None)
