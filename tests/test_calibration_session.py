"""Operator workflow tests. Only disposable keys, generated samples and stub replies."""

import json
import shutil
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from atlaseval.calibration import ballots, pilot, session
from atlaseval.cli import app
from atlaseval.storage import read_json, write_json


def cmd(*args, status=0):
    result = CliRunner().invoke(app, ["calibration", *map(str, args)])
    assert result.exit_code == status, (result.output, result.exception)
    return json.loads(result.stdout) if result.stdout else {}


def enroll(root):
    pytest.importorskip("cryptography")
    for role in ("first", "second", "arbiter"):
        key = root.parent / role
        public = cmd("keygen", "--out", key)["public"]
        shutil.copyfile(public, root / "public" / (role + ".json"))


def sign_kit(root, kit, seat, *, fail_id=None):
    with ZipFile(kit) as z:
        assert set(z.namelist()) == {"packet.json", "review.html", "README.txt"}
        request = ballots.Packet.model_validate_json(z.read("packet.json"))
        assert z.read("review.html") == ballots.form(request)
        assert request.digest in z.read("README.txt").decode()
        assert request.recipient == read_json(root / "public" / (seat + ".json"))["public_key"]
        assert all(
            k not in z.read("packet.json")
            for k in (b"category", b"fixture_", b'"dev01"', b"consensus")
        )
        for m in request.items:
            if request.target == "content":
                assert "P" in m.evidence and set(m.evidence) <= {"P", "D"}
            else:
                assert "R" in m.evidence and all(k == "R" or k.startswith("E") for k in m.evidence)
        packet = root.parent / (kit.stem + ".json")
        packet.write_bytes(z.read("packet.json"))
    votes = []
    for m in request.items:
        verdict = "unknown" if m.missing else "fail" if m.id == fail_id else "pass"
        votes.append(
            dict(
                id=m.id, verdict=verdict, evidence=list(m.evidence), reason="synthetic private note"
            )
        )
    draft = root.parent / "draft.json"
    write_json(draft, dict(packet_sha256=request.digest, votes=votes))
    inbox = "arbitrations" if seat == "arbiter" else "ballots"
    dest = root / inbox / (kit.stem + ".signed.json")
    cmd("sign", packet, draft, "--private-key", root.parent / seat / "reviewer.key", "--out", dest)
    return dest


def test_blank_session_and_material_separation(tmp_path):
    root = tmp_path / "session"
    info = cmd("prepare", "--out", root)
    pin = info["study_sha256"]
    assert info["completed_reviews"] == info["model_calls"] == 0
    assert info["planned_reviews"] == 48
    assert not list(root.rglob("*.key"))
    assert not (root / "assignments").exists()
    current = root / "initial"
    check = cmd(
        "collect", root, "--verify", current, "--study-sha256", pin, "--require-complete", status=1
    )
    assert check["verified"] and not check["collection_complete"]
    s = read_json(current / "summary.json")
    assert s["origin"] == "awaiting_panel" and s["model"] is None
    assert all(
        group["inter_rater"]["agreement"] is None
        and group["model"] is None
        and group["status"] == {"pending": 24}
        for group in s["targets"].values()
    )
    assert "尚未登记" in (current / "report.html").read_text()
    cmd("prepare", "--out", root, status=2)
    cmd("collect", root, "--out", root / "study" / "illegal", status=2)
    cmd("collect", root, "--study-sha256", "f" * 64, "--out", tmp_path / "bad", status=2)
    cmd("dispatch", root, status=2)
    (root / "ballots" / "foo.json").write_text("{}")
    cmd("collect", root, "--out", tmp_path / "ignored", status=2)
    assert not (tmp_path / "ignored").exists()
    (root / "study" / "model-content.json").write_text("{}")
    with pytest.raises(ValueError, match="artifact"):
        session.load(root)


def test_custom_study_no_builtin_reference_or_preview(tmp_path):
    data = pilot.dataset().model_dump()
    dataset = tmp_path / "dataset.json"
    rubric = tmp_path / "rubric.json"
    data["cases"] = data["cases"][:3]
    data["cases"][0]["category"] = "unlabeled"
    write_json(dataset, data)
    write_json(rubric, ballots.DEFAULT_RUBRIC.model_dump())
    root = tmp_path / "session"
    cmd("prepare", "--dataset", dataset, "--out", root, status=2)
    cmd("prepare", "--dataset", dataset, "--rubric", rubric, "--previous", dataset, "--out", root)
    assert read_json(root / "study" / "summary.json")["cases"] == 3
    assert not list(root.glob("study/preview*"))
    assert session.load(root).previous is not None
    data["cases"][0]["sanitized"] = False
    write_json(dataset, data)
    cmd("prepare", "--dataset", dataset, "--rubric", rubric, "--out", tmp_path / "unsafe", status=2)
    assert not (tmp_path / "unsafe").exists()


def test_signed_inboxes_adjudication_and_verify(tmp_path):
    root = tmp_path / "session"
    baseline = session.prepare(root)
    enroll(root)
    info = cmd("dispatch", root)
    pin = info["panel_sha256"]
    assert cmd("dispatch", root, "--verify")["verified"]
    assert len(list((root / "handouts").glob("*.zip"))) == 4
    cmd("dispatch", root, status=2)
    cmd("collect", root, "--panel-sha256", "0" * 64, "--out", tmp_path / "wrong", status=2)
    panel = ballots.Panel.model_validate(read_json(root / "assignments" / "panel.json"))
    data = session.load(root).data
    for seat in ("first", "second"):
        for target in ("content", "process"):
            req, refs = ballots.packet(panel, data, target, seat)
            case = next(m.id for m in req.items if refs[m.id] == "dev01")
            dest = sign_kit(
                root,
                root / "handouts" / f"{seat}-{target}.zip",
                seat,
                fail_id=case if seat == "second" else None,
            )
        if seat == "first":
            progress = cmd(
                "collect", root, "--out", root / "progress", "--require-complete", status=1
            )
            assert progress["completed_reviews"] == 24
            assert progress["pending_disputes"] == 0
    interim = root / "interim"
    initial = cmd(
        "collect", root, "--panel-sha256", pin, "--out", interim, "--require-complete", status=1
    )
    assert initial["pending_disputes"] == 2 and initial["completed_reviews"] == 48
    for target in ("content", "process"):
        kit = interim / f"arbiter-{target}.zip"
        with ZipFile(kit) as z:
            assert len(json.loads(z.read("packet.json"))["items"]) == 1
            assert b"synthetic private note" not in z.read("review.html")
        sign_kit(root, kit, "arbiter")
    final = root / "final"
    result = cmd("collect", root, "--out", final, "--require-complete")
    assert result["collection_complete"] and not result["pending_disputes"]
    assert not list(final.glob("*.zip"))
    assert all("synthetic private note" not in p.read_text() for p in final.iterdir())
    assert cmd("collect", root, "--verify", final, "--summary-sha256", result["summary_sha256"])[
        "verified"
    ]
    for folder, digest in [
        ("initial", baseline["initial_sha256"]),
        ("progress", progress["summary_sha256"]),
        ("interim", initial["summary_sha256"]),
    ]:
        assert cmd("collect", root, "--verify", root / folder, "--summary-sha256", digest)[
            "verified"
        ]
    shutil.copyfile(dest, root / "ballots" / "duplicate.signed.json")
    cmd("collect", root, "--out", tmp_path / "duplicate", status=2)


def test_handouts_need_three_independent_keys(tmp_path):
    root = tmp_path / "session"
    session.prepare(root)
    enroll(root)
    shutil.copyfile(root / "public/first.json", root / "public/arbiter.json")
    cmd("dispatch", root, status=2)
    assert not (root / "assignments").exists()


class FakeCompletion:
    status = 200

    def __init__(self, body, *, usage=True):
        assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "high"
        assert len(body["messages"]) == 2 and not body.get("tools")
        visible = json.loads(body["messages"][1]["content"])
        assert visible.keys() == {"target", "rubric", "evidence", "missing_required_evidence"}
        assert not any(key in str(visible) for key in ("category", "role_id", "dev01", "fixture_"))
        verdict = "unknown" if visible["missing_required_evidence"] else "pass"
        answer = json.dumps(
            dict(
                verdict=verdict,
                evidence=list(visible["evidence"]),
                reason="mock answer for a controlled test",
            )
        )
        self.payload = dict(
            model=body["model"],
            choices=[
                dict(
                    finish_reason="stop",
                    message=dict(content=answer, reasoning_content="do_not_store_private_thoughts"),
                )
            ],
        )
        if usage:
            self.payload.update(
                usage=dict(
                    prompt_tokens=150,
                    completion_tokens=50,
                    prompt_cache_hit_tokens=20,
                    total_tokens=200,
                    completion_tokens_details=dict(reasoning_tokens=20),
                )
            )

    def read(self, size):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@pytest.fixture
def fake_service(tmp_path, monkeypatch):
    from pathlib import Path

    from atlaseval import budget, gateway

    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-key-value")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    profile = Path(__file__).resolve().parents[1] / "configs/calibration-deepseek.json"
    budget.account("atlas-eval", limit=10)
    root = tmp_path / "study"
    session.prepare(root)
    calls = []

    class FakeOpener:
        def open(self, req, timeout):
            assert req.full_url == "https://api.deepseek.com/chat/completions"
            assert req.headers["Authorization"] == "Bearer test-only-key-value"
            body = json.loads(req.data)
            calls.append(body)
            return FakeCompletion(body)

    monkeypatch.setattr(gateway, "build_opener", lambda *_: FakeOpener())
    return root, profile, calls


def test_preflight_never_dispatches_or_changes_the_budget(fake_service, monkeypatch):
    from atlaseval import budget

    root, profile, calls = fake_service
    db = root.parent / "ledger" / "budgets.sqlite3"
    before = db.read_bytes()
    pre = cmd("model", root, "--config", profile)
    assert pre["ready"] and pre["model_calls"] == 0 and pre["plan"]["calls"] == 48
    assert pre["plan"]["study_sha256"] == session.load(root).roster().digest
    assert "test-only-key-value" not in str(pre)
    run = root / "live"
    args = (
        "model",
        root,
        "--config",
        profile,
        "--out",
        run,
        "--execute",
        "--plan-sha256",
        pre["plan_sha256"],
    )
    cmd(*args, status=2)
    cmd(*args, "--allow-upload", "--max-cost-cny", "1", status=2)
    cmd(*args, "--allow-upload", "--max-cost-cny", "nan", status=2)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://bad.invalid")
    info = cmd("model", root, "--config", profile, status=1)
    assert info["blockers"] == ["unexpected_provider_url"]
    cmd(*args, "--allow-upload", "--max-cost-cny", "3", status=2)
    assert not calls and before == db.read_bytes() and not run.exists()
    assert budget.inspect_account("atlas-eval")["remaining"] == 10


def test_model_before_panel_then_signed_comparison(fake_service):
    from atlaseval import budget

    root, profile, calls = fake_service
    pre = cmd("model", root, "--config", profile)
    out = root / "predictions"
    args = (
        "model",
        root,
        "--config",
        profile,
        "--execute",
        "--plan-sha256",
        pre["plan_sha256"],
        "--allow-upload",
        "--max-cost-cny",
        3,
        "--out",
        out,
    )
    receipt = cmd(*args)
    assert len(calls) == receipt["model_calls"] == receipt["reasoning_observed"] == 48
    assert receipt["estimated_cost_cny"] == pytest.approx(48 * (130 * 2 + 20 * 0.04 + 50 * 8) / 1e6)
    assert budget.inspect_account("atlas-eval")["spent"] == pytest.approx(
        receipt["estimated_cost_cny"]
    )
    assert all("do_not_store_private_thoughts" not in f.read_text() for f in out.iterdir())
    cmd(*args, status=2)
    assert len(calls) == 48
    pin = receipt["summary_sha256"]
    assert cmd("verify-model", root, out, "--summary-sha256", pin)["verified"]
    cmd("verify-model", root, out, "--summary-sha256", "0" * 64, status=2)
    combo = ("collect", root, "--model-run", out, "--model-sha256", pin)
    solo = cmd(*combo, "--out", root / "model-only")
    assert solo["model_decisions"] == 48 and solo["completed_reviews"] == 0
    s = read_json(root / "model-only" / "summary.json")
    assert all(
        t["model"]["false_accept_rate"] is None
        and t["model"]["agreement"] is None
        and not t["confirmed"]
        for t in s["targets"].values()
    )
    enroll(root)
    cmd("dispatch", root)
    for seat in ("first", "second"):
        for target in ("content", "process"):
            sign_kit(root, root / "handouts" / f"{seat}-{target}.zip", seat)
    final = cmd(*combo, "--out", root / "complete", "--require-complete")
    assert final["completed_reviews"] == final["model_decisions"] == 48
    s = read_json(root / "complete" / "summary.json")
    assert all(
        t["model"]["compared"] == 21
        and t["model"]["agreement"] == 1
        and t["model"]["false_accept_rate"] is None
        for t in s["targets"].values()
    )
    assert cmd(*combo, "--verify", root / "complete", "--summary-sha256", final["summary_sha256"])[
        "verified"
    ]
    records = out / "calls.jsonl"
    records.write_bytes(b"".join(reversed(records.read_bytes().splitlines(keepends=True))))
    cmd(*combo, "--out", root / "tampered", status=2)
    assert len(calls) == 48


def test_invalid_usage_is_not_retried(fake_service, monkeypatch):
    from atlaseval import budget

    root, profile, calls = fake_service

    def no_usage(self, size):
        self.payload.pop("usage")
        return json.dumps(self.payload).encode()

    monkeypatch.setattr(FakeCompletion, "read", no_usage)
    pin = cmd("model", root, "--config", profile)["plan_sha256"]
    run = root / "incomplete"
    cmd(
        "model",
        root,
        "--config",
        profile,
        "--execute",
        "--plan-sha256",
        pin,
        "--allow-upload",
        "--max-cost-cny",
        3,
        "--out",
        run,
        status=2,
    )
    assert len(calls) == 1
    assert not (run / "summary.json").exists()
    assert read_json(run / "incomplete.json")["uncertain"]
    assert budget.inspect_account("atlas-eval")["reserved"] == 3
    check = cmd("model", root, "--config", profile, status=1)
    assert check["blockers"] == ["unsettled_prior_usage"]
    assert len(calls) == 1


@pytest.mark.parametrize(
    "bad",
    ["reasoning", "evidence", "truncated", "identity", "count", "choice", "duplicate", "role"],
)
def test_reject_bad_replies_before_a_score(fake_service, bad):
    from atlaseval.calibration import judging, providers

    root, profile, _ = fake_service
    cfg = providers.Config.validate_python(read_json(profile))
    req, item, body = next(judging._jobs(session.load(root), cfg))
    doc = FakeCompletion(body).payload
    choice = doc["choices"][0]
    message = choice["message"]
    if bad == "reasoning":
        message.pop("reasoning_content")
        doc["usage"].pop("completion_tokens_details")
    elif bad == "truncated":
        choice["finish_reason"] = "length"
    elif bad == "evidence":
        message["content"] = '{"verdict":"pass","evidence":["X"],"reason":"invalid"}'
    elif bad == "identity":
        doc["model"] = "other"
    elif bad == "count":
        doc["usage"]["total_tokens"] = 42
    elif bad == "choice":
        doc["choices"].append(choice)
    elif bad == "role":
        message["tool_calls"] = [{"name": "unexpected"}]
    else:
        message["content"] = (
            '{"verdict":"fail","verdict":"pass","reason":"invalid","evidence":["P"]}'
        )
    with pytest.raises(ValueError):
        answer, _ = judging._decode(json.dumps(doc), cfg, item)
        ballots.validate(req, ballots.Ballot(packet_sha256=req.digest, votes=[answer]))


def test_local_configuration_is_checked_without_starting_inference(tmp_path, monkeypatch):
    import os

    from atlaseval.calibration import providers

    monkeypatch.setattr(providers, "local", lambda *args: pytest.fail("unexpected launch"))
    root = tmp_path / "local"
    session.prepare(root)
    config = tmp_path / "profile.json"
    server = tmp_path / "server"
    server.write_bytes(b"test")
    server.chmod(0o700)
    weights = tmp_path / "model.gguf"
    weights.write_bytes(b"stub")
    profile = dict(
        provider="llama.cpp",
        model="test-only",
        threads=1,
        seed=10,
        reasoning_budget=256,
        max_output=768,
    )
    write_json(config, profile)
    args = ("model", root, "--config", config)
    assert cmd(*args, status=1)["model_calls"] == 0
    if os.name != "posix":
        return
    args = (*args, "--server", server, "--weights", weights)
    plan = cmd(*args)
    assert plan["ready"] and plan["plan"]["assets"]["weights_sha256"]
    weights.write_bytes(b"replaced")
    cmd(
        *args,
        "--execute",
        "--plan-sha256",
        plan["plan_sha256"],
        "--out",
        root / "should-not-exist",
        status=2,
    )
    assert not (root / "should-not-exist").exists()
    write_json(config, dict(profile, weights_sha256=plan["plan"]["assets"]["weights_sha256"]))
    assert cmd(*args, status=1)["blockers"] == ["weights_sha256_mismatch"]


def test_changed_rubric_forbids_earlier_receipts(fake_service):
    root, profile, _ = fake_service
    pin = cmd("model", root, "--config", profile)["plan_sha256"]
    out = root / "model"
    receipt = cmd(
        "model",
        root,
        "--config",
        profile,
        "--execute",
        "--plan-sha256",
        pin,
        "--allow-upload",
        "--max-cost-cny",
        3,
        "--out",
        out,
    )
    other = root.parent / "other"
    rule = root.parent / "v2.json"
    write_json(rule, {**ballots.DEFAULT_RUBRIC.model_dump(), "revision": "v2"})
    session.prepare(other, root / "study" / "dataset.json", rule)
    cmd(
        "collect",
        other,
        "--model-run",
        out,
        "--model-sha256",
        receipt["summary_sha256"],
        "--out",
        other / "report",
        status=2,
    )
    assert not (other / "report").exists()
