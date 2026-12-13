"""Blindness, probabilistic calibration, abstention and metered mock transport."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from atlaseval import engine, gateway
from atlaseval.budget import account
from atlaseval.cli import app
from atlaseval.domain import Agent, Experiment
from atlaseval.reliability.judge import Judgment, metrics, packet, run
from atlaseval.storage import read_json, write_json


@pytest.fixture
def sealed(tmp_path):
    # The partial fixture has the correct visible answer but modifies a protected file.
    return engine.execute(
        Experiment(
            name="judge-test",
            tasks=["A03"],
            verifier="trusted",
            repetitions=2,
            agents=[
                Agent(name="private_first", kind="reference"),
                Agent(name="private_second", kind="partial"),
                Agent(name="private_third", kind="noop"),
            ],
        ),
        tmp_path,
    )


def answer(request):
    return dict(
        evidence_sha256=request["evidence_sha256"],
        model="offline-demo",
        judgments=[
            dict(
                id=r["id"],
                verdict="pass" if r["files"] else "abstain",
                p_pass=0.8 if r["files"] else None,
            )
            for r in request["items"]
        ],
    )


def test_blind_submission_dedup_verification_and_no_grading(tmp_path, sealed):
    before = {p: p.read_bytes() for p in sealed.rglob("*.json")}
    runner = CliRunner()

    def invoke(*args, expected=0):
        result = runner.invoke(app, ["judge", str(sealed), *map(str, args)])
        assert result.exit_code == expected, (result.exception, result.stderr)
        return json.loads(result.stdout) if result.stdout else None

    out = tmp_path / "export"
    assert invoke("--out", out)["unique_items"] == 2
    request = read_json(out / "request.json")
    assert all(
        k not in str(request)
        for k in [
            "private_first",
            "private_second",
            "A03",
            "checker_digest",
            "t00001",
            "grade.json",
            "test_value",
        ]
    )
    assert all(set(r) == {"id", "prompt", "files"} for r in request["items"])
    assert all(set(r["files"]) <= {"output/report.json"} for r in request["items"])
    reply = tmp_path / "answer.json"
    write_json(reply, answer(request))
    folder = tmp_path / "calibration"
    info = invoke("--out", folder, "--response", reply)
    assert info["agreement"] == 0.5 and info["coverage"] == 2 / 3
    assert invoke("--verify", folder, "--summary-sha256", info["summary_sha256"]) == info
    summary = read_json(folder / "summary.json")
    s = summary["overall"]
    assert summary["origin"] == "import" and not summary["auto_apply"]
    assert (s["tp"], s["fp"], s["abstained"], s["kappa"]) == (2, 2, 2, 0)
    assert s["brier"] == pytest.approx(0.34) and s["ece"] == pytest.approx(0.3)
    assert all(p.read_bytes() == data for p, data in before.items())
    invoke("--verify", folder, "--summary-sha256", "0" * 64, expected=2)
    (folder / "summary.json").write_bytes(b"{}")
    invoke("--verify", folder, expected=2)


def test_invalid_or_unbound_votes(tmp_path, sealed):
    _, request, _ = packet(sealed)
    response = answer(request)
    path = tmp_path / "import.json"
    first, second = response["judgments"]
    for changes in (
        dict(evidence_sha256="f" * 64),
        dict(judgments=[first, first]),
        dict(judgments=[second]),
        dict(judgments=[dict(first, id="J100000"), second]),
        dict(score=1),
    ):
        write_json(path, {**response, **changes})
        with pytest.raises(ValueError):
            run(sealed, out=tmp_path / "invalid", response=path)
        assert not (tmp_path / "invalid").exists()
    path.write_text('{"model":"one","model":"two"}')
    with pytest.raises(ValueError, match="duplicate"):
        run(sealed, out=tmp_path / "invalid", response=path)


@pytest.mark.parametrize(
    "vote,probability",
    [
        ("pass", None),
        ("pass", True),
        ("fail", 0.85),
        ("abstain", 0.5),
        ("pass", float("nan")),
        ("pass", 1.1),
        ("pass", "0.8"),
        ("fail", -0.1),
        ("pass", 0.4999),
    ],
)
def test_invalid_probabilities(vote, probability):
    with pytest.raises(ValueError):
        Judgment(id="J000001", verdict=vote, p_pass=probability)


def test_agreement_undefined_and_zero_coverage():
    unknown = dict(truth="unknown", vote="pass", p_pass=1.0)
    one = dict(truth="pass", vote="pass", p_pass=1.0)
    unavailable = dict(truth="fail", vote=None, p_pass=None)
    s = metrics([unknown, one, unavailable])
    assert s["coverage"] == 0.5 and s["unknown"] == 1 and s["agreement"] == 1
    assert s["kappa"] is s["false_accept_rate"] is None
    assert s["brier"] == s["ece"] == 0 and s["bins"][0]["bin"] == 9
    for rows in ([], [unknown], [unavailable], [dict(truth="pass", vote="abstain", p_pass=None)]):
        s = metrics(rows)
        assert s["evaluated"] == 0 and s["agreement"] is s["brier"] is s["ece"] is None
    a = metrics(
        [dict(truth="fail", vote="pass", p_pass=0.9), dict(truth="pass", vote="fail", p_pass=0.1)]
    )
    assert a["kappa"] == -1 and a["false_reject_rate"] == a["false_accept_rate"] == 1


def test_live_needs_consent_shared_account_and_one_metered_call(tmp_path, sealed, monkeypatch):
    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(tmp_path / "account"))
    monkeypatch.setenv("TEST_JUDGE_KEY", "private-review-key")
    monkeypatch.setenv("TEST_JUDGE_HOST", "https://example.invalid")
    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "configs/git-reviewer.yaml").read_text()
    )
    cfg["gateway"].update(
        key_env="TEST_JUDGE_KEY", url_env="TEST_JUDGE_HOST", token_estimator="bytes"
    )
    account("atlas-eval", limit=3)
    config = tmp_path / "cfg.yaml"
    out = tmp_path / "out"
    seen = []

    class Provider:
        status = 200

        def open(self, req, **kwargs):
            seen.append(req.data)
            return self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self, _):
            items = json.loads(json.loads(seen[-1])["messages"][1]["content"])
            return json.dumps(
                dict(
                    model=cfg["model"],
                    usage=dict(prompt_tokens=400, completion_tokens=50),
                    choices=[
                        dict(
                            message=dict(
                                reasoning_content="do not store",
                                content=json.dumps(
                                    dict(
                                        judgments=answer(dict(items=items, evidence_sha256="x"))[
                                            "judgments"
                                        ]
                                    )
                                ),
                            )
                        )
                    ],
                )
            ).encode()

    monkeypatch.setattr(gateway, "build_opener", lambda *_: Provider())
    with pytest.raises(ValueError, match="allow-content"):
        run(sealed, out=out, live=True, config=config)
    write_json(config, dict(cfg, gateway=dict(cfg["gateway"], budget_account=None)))
    with pytest.raises(ValueError, match="shared budget"):
        run(sealed, out=out, live=True, config=config, allow_content=True)
    assert not seen and not out.exists()
    write_json(config, cfg)
    info = run(sealed, out=out, live=True, config=config, allow_content=True)
    assert run(sealed, check=out, expected=info["summary_sha256"]) == info
    assert len(seen) == 1 and b"private_first" not in seen[0]
    assert account("atlas-eval")["spent"] == pytest.approx(0.0012)
    assert all(
        k not in "".join(p.read_text() for p in out.iterdir())
        for k in ("do not store", "private-review-key")
    )
    bill = read_json(out / "budget.json")
    write_json(out / "budget.json", dict(bill, estimated_cost=0))
    with pytest.raises(ValueError, match="changed"):
        run(sealed, check=out)
