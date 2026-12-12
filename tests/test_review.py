import json
from pathlib import Path

import pytest
import yaml

from atlaseval import engine
from atlaseval.domain import Agent, Experiment
from atlaseval.review import Review, packet, run_review, validate
from atlaseval.storage import fingerprint, read_json, write_json


def sample(tmp_path):
    return engine.execute(
        Experiment(
            name="demo",
            tasks=["A03"],
            agents=[
                Agent(name="secret_name", kind="noop"),
                Agent(name="baseline", kind="reference"),
            ],
            verifier="trusted",
        ),
        tmp_path,
    )


def idea(*keys):
    return dict(
        evidence=list(keys),
        area="verification",
        hypothesis="Missing coverage",
        change="Verify output",
        experiment="Compare pass rates on fresh tasks",
        risk="Extra time",
        metric="pass_at_1",
        confidence="low",
    )


def test_offline_review_is_bound_to_grades_and_cannot_promote(tmp_path):
    root = sample(tmp_path)
    before = {p: p.read_bytes() for p in root.rglob("*.json")}
    out = run_review(root)
    request = read_json(out / "request.json")
    assert all(x not in str(request) for x in ("secret_name", "events.jsonl", "report.json", "A03"))
    assert not (out / "candidates.jsonl").exists()
    response = tmp_path / "response.json"
    raw = {"evidence_sha256": request["evidence_sha256"], "review": {"proposals": [idea("E0001")]}}
    write_json(response, raw)
    dest = run_review(root, response=response)
    item = json.loads((dest / "candidates.jsonl").read_text())
    assert not item["promotion"]["auto_apply"] and item["state"] == "proposed"
    assert item["evidence"][0]["trial"] == "t00001"
    assert all(p.read_bytes() == b for p, b in before.items())
    write_json(response, {**raw, "evidence_sha256": "stale"})
    with pytest.raises(ValueError, match="another evidence"):
        run_review(root, response=response)


def test_review_rejects_invalid_citations_and_unknown_cause(tmp_path):
    data = packet(sample(tmp_path))
    for keys in [["X"], ["E0001", "E0002"], ["E0001", "E0001"]]:
        with pytest.raises(ValueError):
            validate(Review(proposals=[idea(*keys)]), data)
    with pytest.raises(ValueError, match="missing plan"):
        validate(Review(proposals=[{**idea("E0001"), "metric": "plan_acceptance"}]), data)
    data["facts"][0]["verdict"] = "unknown"
    with pytest.raises(ValueError, match="require instrumentation"):
        validate(Review(proposals=[idea("E0001")]), data)
    with pytest.raises(ValueError):
        Review(proposals=[{**idea("E0001"), "verdict": "pass"}])


def test_review_rejects_changed_evidence(tmp_path):
    root = sample(tmp_path)
    p = root / "trials/t00001/receipt.json"
    write_json(p, {**read_json(p), "note": "altered"})
    with pytest.raises(ValueError, match="evidence mismatch"):
        packet(root)


def test_review_single_call_billing_and_redaction(tmp_path, monkeypatch):
    root = sample(tmp_path)
    from atlaseval import gateway

    cfg = yaml.safe_load(Path("configs/reviewer.yaml").read_text())
    cfg["gateway"]["token_estimator"] = "bytes"
    cfg["gateway"]["url_env"] = "REVIEW_URL"
    cfg["gateway"]["key_env"] = "REVIEW_KEY"
    from atlaseval.budget import account

    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(tmp_path / "budget"))
    cfg["gateway"]["budget_account"] = "team"
    account("team", limit=3, spent=0.1)
    monkeypatch.setenv("REVIEW_URL", "https://example.invalid")
    monkeypatch.setenv("REVIEW_KEY", "test-value-secret")
    config = tmp_path / "reviewer.yaml"
    config.write_text(yaml.safe_dump(cfg))
    seen = []

    class Provider:
        status = 200

        def open(self, req, **kw):
            seen.append(req.data)
            return self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self, _):
            return json.dumps(
                {
                    "model": cfg["model"],
                    "usage": {"prompt_tokens": 400, "completion_tokens": 50},
                    "choices": [
                        {
                            "message": {
                                "reasoning_content": "never save this",
                                "content": json.dumps({"proposals": [idea("E0001")]}),
                            }
                        }
                    ],
                }
            ).encode()

    monkeypatch.setattr(gateway, "build_opener", lambda *_: Provider())
    with pytest.raises(ValueError, match="--live"):
        run_review(root, config=config)
    dest = run_review(root, config=config, live=True)
    assert len(seen) == 1 and b"secret_name" not in seen[0] and b"test-value-secret" not in seen[0]
    bill = read_json(dest / "budget.json")
    assert bill["estimated_cost"] == pytest.approx(0.0012) and bill["tokens"] == 450
    assert account("team")["spent"] == pytest.approx(
        0.1 + read_json(dest / "budget.json")["estimated_cost"]
    )
    assert account("team")["reserved"] == 0
    assert all("never save this" not in p.read_text() for p in dest.glob("*"))
    assert read_json(dest / "review.json")["evidence_sha256"] == fingerprint(packet(root))


def test_packet_exports_only_numeric_request_details(tmp_path, monkeypatch):
    original = engine.attempt

    def scripted(*args, **kwargs):
        r = original(*args, **kwargs)
        receipt = r.model_dump()
        receipt["trace"] = [
            dict(
                kind="model",
                name="never_echo",
                source="gateway",
                status="ok",
                sent=90,
                received=8,
                reasoning_tokens=3,
                cached=5,
                estimated_input=94,
            )
        ]
        receipt["telemetry"]["plan_error_fields"] = ["nodes[1].private_key.paths"]
        receipt["telemetry"].update(
            planner_attempts=2,
            first_plan_error="SCHEMA_INVALID",
            first_plan_error_fields=["nodes.[].private_key"],
            plan_schema_valid=True,
            writer_targets_without_read=1,
        )
        return type(r).model_validate(receipt)

    monkeypatch.setattr(engine, "attempt", scripted)
    root = sample(tmp_path)
    row = packet(root)["facts"][0]
    assert row["model_calls"] == [
        dict(input=90, output=8, reasoning=3, cached_input=5, estimated_input=94)
    ]
    assert "never_echo" not in str(row) and "private_key" not in str(row)
    assert row["reasoning_tokens"] == 3
    assert row["first_plan_error_fields"] == ["nodes.[].?"]
    assert row["planner_attempts"] == 2 and row["writer_targets_without_read"] == 1
    assert row["plan_schema_valid"] and not row["plan_frozen"]
