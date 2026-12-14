"""Exercise a broken provider stream against a local server and a disposable ledger."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from typer.testing import CliRunner

from atlaseval import engine, evidence, recovery, report
from atlaseval.budget import account, reconcile
from atlaseval.cli import app
from atlaseval.domain import Agent, Assertion, Case, Experiment, GatewayConfig
from atlaseval.storage import read_json, write_json


@pytest.fixture
def provider(monkeypatch, tmp_path):
    calls = []

    class Mock(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(self.path)
            self.send_response(200)
            if len(calls) == 3:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"2\r\n{}\r\n")
                self.close_connection = True
                return
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    dict(
                        model="sample",
                        choices=[dict(message=dict(content="wrong" if len(calls) == 2 else "ok"))],
                        usage=dict(prompt_tokens=10, completion_tokens=2),
                    )
                ).encode()
            )

    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(tmp_path / "db"))
    account("recovery", limit=2)
    with ThreadingHTTPServer(("127.0.0.1", 0), Mock) as service:
        monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{service.server_port}")
        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield calls
        finally:
            service.shutdown()
            thread.join()


def experiment(limit=1):
    return Experiment(
        name="stream",
        model="sample",
        tasks=["one"],
        cases={"one": Case(prompt="respond", assertions={"result": Assertion(expected="ok")})},
        repetitions=5,
        verifier="trusted",
        agents=[Agent(name="agent", kind="chat")],
        gateway=GatewayConfig(
            provider="openai",
            budget_account="recovery",
            run_cost=limit,
            max_output=20,
            context_window=1000,
            input_per_million=2,
            output_per_million=8,
        ),
    )


def test_sealed_plan_does_not_retry_or_change_account(tmp_path, provider):
    root = engine.execute(experiment(), tmp_path, live=True)
    old = (root / "seal.json").read_bytes()
    bill = read_json(root / "budget.json")
    assert bill["uncertain"] and len(provider) == 3
    before = account("recovery")
    cli = CliRunner()
    check = cli.invoke(app, ["resume", str(root)])
    assert check.exit_code == 0, check.output
    plan = json.loads(check.output)
    assert plan["selected"] == plan["deferred"] == ["t00004", "t00005"]
    assert plan["interrupted"] == ["t00003"] and plan["keep"] == ["t00001", "t00002"]
    assert "reconcile" in str(plan["blockers"])
    with pytest.raises(ValueError, match="reconcile"):
        recovery.resume(root, live=True, retry_interrupted=True)
    assert len(provider) == 3 and account("recovery") == before
    reconcile("recovery", bill["reservation_id"], 0.4)
    with pytest.raises(ValueError, match="live"):
        recovery.resume(root, retry_interrupted=True)
    child = recovery.resume(root, live=True, retry_interrupted=True)
    assert len(provider) == 6
    m, _, grades = evidence.verify(child)
    assert [g.verdict for g in grades] == ["pass", "fail", "pass", "pass", "pass"]
    assert m["recovery"]["selected"] == ["t00003", "t00004", "t00005"]
    assert (root / "seal.json").read_bytes() == old
    assert read_json(child / "budget.json")["limit"] == 0.6
    assert account("recovery")["spent"] == pytest.approx(0.400108)
    summary = report.render(child)
    assert summary["budget"]["prior_charges"] == 0.4
    assert summary["budget"]["cumulative_known_cost"] == pytest.approx(0.400108)
    assert summary["agents"]["agent"]["estimated_per_success"] is None
    assert not summary["pareto"]
    recovery.verify_parent(root, child)
    assert cli.invoke(app, ["verify", str(child), "--parent", str(root)]).exit_code == 0
    with pytest.raises(ValueError, match="already resumed"):
        recovery.resume(root, live=True, retry_interrupted=True)
    assert len(provider) == 6


def test_isolated_hold_lets_independent_slots_run(tmp_path, provider):
    root = engine.execute(experiment(), tmp_path, live=True, isolate_usage=True)
    bill = read_json(root / "budget.json")
    assert len(provider) == 5 and bill["uncertain"]
    assert bill["unsettled"] == pytest.approx(0.00216)
    assert bill["isolated_hold"] == pytest.approx(0.00216)
    assert account("recovery")["reserved"] == 1
    m, _, grades = evidence.verify(root)
    assert m["isolate_usage"] and [g.verdict for g in grades] == [
        "pass",
        "fail",
        "unknown",
        "pass",
        "pass",
    ]
    assert grades[2].receipt.service["usage_complete"] is False
    assert recovery.inspect(root).selected == []
    assert recovery.inspect(root, retry_interrupted=True).selected == ["t00003"]
    assert len(provider) == 5


def test_held_amount_never_spent_twice(tmp_path, provider):
    root = engine.execute(experiment(0.003), tmp_path, live=True, isolate_usage=True)
    assert len(provider) == 3
    assert recovery.inspect(root).selected == ["t00004", "t00005"]
    assert read_json(root / "budget.json")["unsettled"] == pytest.approx(0.00216)
    assert (
        len(
            [
                line
                for line in (root / "events.jsonl").read_text().splitlines()
                if json.loads(line)["phase"] == "deferred"
            ]
        )
        == 2
    )


def test_unstarted_then_explicit_retry_preserves_ancestry(tmp_path, provider):
    root = engine.execute(experiment(), tmp_path, live=True)
    bill = read_json(root / "budget.json")
    reconcile("recovery", bill["reservation_id"], 0.25)
    child = recovery.resume(root, live=True)
    assert len(provider) == 5 and read_json(child / "budget.json")["limit"] == 0.75
    assert recovery.inspect(child).info["interrupted"] == ["t00003"]
    final = recovery.resume(child, live=True, retry_interrupted=True)
    assert len(provider) == 6 and read_json(final / "budget.json")["limit"] == pytest.approx(
        0.749928
    )
    recovery.verify_parent(child, final)
    with pytest.raises(ValueError, match="parent mismatch"):
        recovery.verify_parent(root, final)
    with pytest.raises(ValueError, match="no eligible"):
        recovery.resume(final, live=True, retry_interrupted=True)


def test_parent_tampering_refused_before_dispatch(tmp_path, provider):
    root = engine.execute(experiment(), tmp_path, live=True)
    grade = root / "trials/t00001/grade.json"
    write_json(grade, dict(read_json(grade), verdict="unknown"))
    with pytest.raises(ValueError, match="original grade changed"):
        recovery.resume(root, live=True)
    assert len(provider) == 3


def abrupt_run(tmp_path, phase="attempt", exp=None):
    import subprocess
    import sys

    exp = exp or Experiment(
        name="aborted",
        agents=[Agent(kind="reference", name="ref")],
        tasks=["H01"],
        repetitions=4,
        verifier="trusted",
    )
    base = tmp_path / "aborted"
    code = """
import os,sys
from pathlib import Path
from atlaseval import engine,grading
from atlaseval.domain import Experiment
exp=Experiment.model_validate_json(sys.stdin.read())
obj,name=(engine,"attempt") if sys.argv[1]=="attempt" else (grading,"score")
original=getattr(obj,name)
def stop_on_second(*args,**kw):
    receipt_or_slot=args[0] if name=="attempt" else args[2].slot
    if receipt_or_slot.id=="t00002":
        os._exit(17)
    return original(*args,**kw)
setattr(obj,name,stop_on_second)
engine.execute(exp,Path(sys.argv[2]),live=bool(exp.gateway))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, phase, str(base)],
        input=exp.model_dump_json(),
        text=True,
        timeout=20,
    )
    assert result.returncode == 17
    (root,) = base.iterdir()
    assert not (root / "seal.json").exists()
    return root


def test_recover_after_process_exit(tmp_path):
    from atlaseval.checkpoint import recover

    root = abrupt_run(tmp_path)
    restored = recover(root)
    assert not (root / "seal.json").exists()
    m, _, grades = evidence.verify(restored)
    assert [g.verdict for g in grades] == ["pass", "unknown", "unknown", "unknown"]
    assert m["checkpoint_import"]["states"] == {
        "t00001": "scored",
        "t00002": "interrupted",
        "t00003": "deferred",
        "t00004": "deferred",
    }
    with pytest.raises(ValueError, match="already imported"):
        recover(root)
    assert recovery.inspect(restored).selected == ["t00003", "t00004"]
    child = recovery.resume(restored, retry_interrupted=True)
    recovery.verify_parent(restored, child)
    assert all(g.verdict == "pass" for g in evidence.verify(child)[2])
    with pytest.raises(ValueError, match="already sealed"):
        recover(child)


def test_recover_only_grades_unfinished_receipt(tmp_path, monkeypatch):
    from atlaseval.checkpoint import recover

    root = abrupt_run(tmp_path, "score")
    monkeypatch.setattr(engine, "attempt", lambda *args: pytest.fail("agent was relaunched"))
    with pytest.raises(ValueError, match="trust-local"):
        recover(root)
    restored = recover(root, trust_local=True)
    assert recovery.inspect(restored).info["keep"] == ["t00001", "t00002"]
    assert recovery.inspect(restored).info["interrupted"] == []


def test_recover_cannot_settle_a_crashed_run(tmp_path, provider):
    from atlaseval.checkpoint import recover

    root = abrupt_run(tmp_path, "attempt", experiment())
    before = account("recovery")
    restored = recover(root)
    assert len(provider) == 1 and before == account("recovery")
    assert before["reserved"] == 1
    with pytest.raises(ValueError, match="reconcile"):
        recovery.resume(restored, live=True)
    assert len(provider) == 1


def test_recover_rejects_active_and_corrupted_sources(tmp_path):
    import os

    from atlaseval.checkpoint import recover

    root = abrupt_run(tmp_path)
    state = read_json(root / "checkpoint.json")
    write_json(root / "checkpoint.json", dict(state, owner=os.getpid()))
    with pytest.raises(ValueError, match="active"):
        recover(root)
    write_json(root / "checkpoint.json", state)
    (root / "inputs" / "H01" / "windows.py").write_text("changed")
    with pytest.raises(ValueError, match="inputs changed"):
        recover(root)


def test_concurrent_resumers_get_one_claim(tmp_path, provider):
    from concurrent.futures import ThreadPoolExecutor

    root = engine.execute(experiment(), tmp_path, live=True)
    reconcile("recovery", read_json(root / "budget.json")["reservation_id"], 0.25)
    jobs = [recovery.inspect(root, retry_interrupted=True) for _ in range(2)]
    barrier = threading.Barrier(2)

    def go(job):
        barrier.wait(timeout=10)
        try:
            return engine.execute(job.exp, root.parent, continuation=job, live=True)
        except ValueError as exc:
            assert "already resumed" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        children = [x for x in pool.map(go, jobs) if x]
    assert len(children) == 1 and len(provider) == 6
    assert set(tmp_path.glob("stream-*")) == {root, children[0]}
    recovery.verify_parent(root, children[0])


def test_engine_change_is_explicit_but_never_overrides_endpoint(tmp_path, provider, monkeypatch):
    root = engine.execute(experiment(), tmp_path, live=True)
    reconcile("recovery", read_json(root / "budget.json")["reservation_id"], 0.2)
    monkeypatch.setattr(engine, "engine_digest", lambda: "0" * 64)
    with pytest.raises(ValueError, match="engine changed"):
        recovery.resume(root, live=True)
    with monkeypatch.context() as changed:
        changed.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:1")
        with pytest.raises(ValueError, match="identity changed"):
            recovery.resume(root, live=True, allow_engine_change=True)
    assert len(provider) == 3
    child = recovery.resume(root, live=True, allow_engine_change=True, retry_interrupted=True)
    assert len(provider) == 6
    recovery.verify_parent(root, child)
    assert report.render(child)["recovery"]["parent_engine_digest"] != "0" * 64


def test_offline_plan_without_account_does_not_create_one(tmp_path, provider, monkeypatch):
    root = engine.execute(experiment(), tmp_path, live=True)
    other = tmp_path / "nonexistent"
    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(other))
    assert "cannot read original" in str(recovery.inspect(root).info["blockers"])
    assert not other.exists()


def test_effectful_and_verifier_unknowns_are_not_retried(tmp_path, provider):
    root = engine.execute(experiment(), tmp_path, live=True)
    g = evidence.verify(root)[2][2]
    for extra in (
        {"service": {"write_keys": 1}},
        {"service": {"effects": ["effect"]}},
        {"execution": "completed"},
    ):
        candidate = g.model_copy(update={"receipt": g.receipt.model_copy(update=extra)})
        assert recovery.classify(candidate) == "review"


def test_recovery_refuses_changed_grade_and_no_double_run(tmp_path):
    from atlaseval.checkpoint import recover

    root = abrupt_run(tmp_path)
    path = root / "trials/t00001/grade.json"
    write_json(path, dict(read_json(path), verdict="fail"))
    with pytest.raises(ValueError, match="committed grade"):
        recover(root)
