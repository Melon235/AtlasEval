import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError

import pytest

from atlaseval.adapters.generic import post
from atlaseval.domain import Agent, GatewayConfig, Limits
from atlaseval.gateway import Ledger, Meter, serve


def ledger(**opts):
    return Ledger(
        GatewayConfig(
            input_per_million=2,
            output_per_million=8,
            cached_per_million=0.04,
            context_window=1000,
            max_output=20,
            **opts,
        )
    )


def meter(billing=None, **limits):
    return Meter(
        billing or ledger(), Agent(kind="chat", name="a", limits=Limits(**limits)), "pinned", 10
    )


def data(**extra):
    return dict(
        model="requested", messages=[{"role": "user", "content": "private content"}], **extra
    )


def test_explicit_thinking_control_and_default_passthrough():
    body = data(thinking={"type": "enabled"}, reasoning_effort="high")
    meter().chat(body)
    assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "high"
    meter(ledger(thinking="disabled")).chat(body)
    assert body["thinking"] == {"type": "disabled"} and "reasoning_effort" not in body


def test_sse_and_limits():
    trial = meter(requests=2)
    body = data(stream=True, max_completion_tokens=50)
    code, payload = trial.chat(body)
    assert code == 200 and body["model"] == "pinned" and body["max_tokens"] == 20
    assert b"data: [DONE]" in payload and trial.tokens == 14
    assert trial.cost == pytest.approx((2 * 8 + 4 * 0.04 + 2 * 8) / 1e6)
    assert trial.chat(data())[0] == 200 and trial.tokens == 28
    assert trial.chat(data())[0] == 403 and trial.blocked == "requests"
    assert "private content" not in str(trial.trace)
    for opts in [{"tokens": 10}, {"cost": 0.001}]:
        current = meter(**opts)
        assert current.chat(data())[0] == 403 and current.tokens == 0
        assert current.blocked in opts
    expired = meter()
    expired.deadline = 0
    assert expired.chat(data())[0] == 403 and expired.blocked == "time"


def test_concurrent_reservations_are_global():
    billing = ledger(run_cost=0.0022)
    trials = [meter(billing) for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        permits = list(pool.map(lambda m: m.admit(data()), trials))
    assert sum(p is not None for p in permits) == 1
    assert 0 < billing.held <= billing.config.run_cost
    assert all(m.blocked == "run_cost" for m, p in zip(trials, permits, strict=True) if not p)


def test_gateway_auth_and_tools():
    with serve(meter()) as m:
        with pytest.raises(HTTPError) as exc:
            post(m.url + "/tools", {}, 3, "wrong-token")
        assert exc.value.code == 401
        with pytest.raises(HTTPError) as exc:
            post(m.url + "/tools", {}, 3, m.key)
        assert exc.value.code == 400
        assert (
            post(m.url + "/tools", {"op": "read", "key": "private text"}, 3, m.key)["value"]
            == "PRIVATE TEXT"
        )
        assert "private text" not in str(m.operations)
        assert post(m.url + "/chat/completions", data(), 3, m.key)["model"] == "pinned"
    assert m.closed and m.chat(data())[0] == 403


def test_provider_usage_missing_pauses_every_trial(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(
                (
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                    self.headers["Authorization"],
                )
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"model":"pinned","choices":[]}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{server.server_port}")
            monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
            billing = ledger(provider="openai", run_cost=5)
            first = meter(billing)
            first.chat(data())
            assert billing.uncertain and first.uncertain and billing.held > 0
            assert meter(billing).chat(data())[0] == 403
            assert len(seen) == 1 and seen[0][1] == "Bearer test-only"
            assert seen[0][0]["model"] == "pinned" and "test-only" not in str(first.trace)
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("stream", [True, False])
def test_incomplete_chunked_response_stops_billing_without_replay(monkeypatch, stream):
    seen = []

    class Interrupted(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            # Even a complete-looking payload is untrusted without the final chunk.
            partial = b'{"usage":{"prompt_tokens":15,"completion_tokens":4}}'
            if stream:
                partial = b"data: " + partial + b"\n\n"
            self.wfile.write(b"%x\r\n" % len(partial) + partial + b"\r\n")
            self.close_connection = True

    with ThreadingHTTPServer(("127.0.0.1", 0), Interrupted) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("DEEPSEEK_BASE_URL", f"http://127.0.0.1:{server.server_port}")
            monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
            billing = ledger(provider="openai", run_cost=5)
            first = meter(billing)
            status, body = first.chat(data(stream=stream))
            assert status == 502 and body["error"]["code"] == "incomplete_provider_response"
            assert first.trace[-1].status == "error" and first.trace[-1].http_status == 502
            assert first.trace[-1].diagnostic_code == "PROVIDER_FAILURE"
            assert first.providers_failed == 1 and first.tokens == 0
            assert billing.uncertain and first.uncertain and billing.held > 0
            assert billing.spent == 0 and first.pending == 0
            assert meter(billing).chat(data())[0] == 403
            assert len(seen) == 1 and "private content" not in str(first.trace)
        finally:
            server.shutdown()
            worker.join()


def test_token_precheck_reserves_only_estimate_and_bills_reported_usage():
    # A long instruction shouldn't exhaust 100k tokens because it contains many bytes.
    billing = ledger()
    billing.estimate = lambda body: 14_700
    trial = meter(billing, tokens=100_000)
    trial.tokens = 43_141
    prompt = dict(data(), messages=[{"role": "user", "content": "abcd" * 15000}])
    assert trial.chat(prompt)[0] == 200
    assert trial.tokens == 43_155
    assert trial.trace[-1].estimated_input == 14700 and trial.trace[-1].sent == 12
    trial.tokens = 90_000
    code, error = trial.chat(data())
    assert code == 403 and error["error"]["code"] == "trial_budget_exhausted"
    assert trial.trace[-1].remaining_tokens == 10000
    assert trial.trace[-1].estimated_input == 14700


def test_retryable_rate_limit_distinct_from_trial_cap():
    from atlaseval.domain import Fault

    trial = Meter(
        ledger(),
        Agent(kind="chat", name="mock", faults=[Fault(target="model", effect="rate_limit")]),
        "demo",
        5,
    )
    assert trial.chat(data())[0] == 429 and not trial.blocked
    assert trial.chat(data())[0] == 200


def test_tokenizer_downloads_only_pinned_data(tmp_path, monkeypatch):
    import io
    import zipfile

    from atlaseval import token_count as counter
    from atlaseval.storage import sha

    path = tmp_path / "cache" / "tokenizer.json"
    monkeypatch.setenv("ATLAS_EVAL_V4_TOKENIZER", str(path))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("deepseek_v4_tokenizer/tokenizer.json", b"{}")
        z.writestr("deepseek_v4_tokenizer/deepseek_tokenizer.py", "raise ValueError('never run')")
    monkeypatch.setattr(counter, "urlopen", lambda *_args, **_kwargs: io.BytesIO(buf.getvalue()))
    with pytest.raises(ValueError, match="checksum"):
        counter.fetch()
    assert not path.exists()
    monkeypatch.setattr(counter, "SHA256", sha(b"{}"))
    assert counter.fetch() == path and path.read_bytes() == b"{}"
    assert list(path.parent.iterdir()) == [path]
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="checksum"):
        counter.fetch()


def test_v4_text_estimate_does_not_truncate(tmp_path, monkeypatch):
    tk = pytest.importorskip("tokenizers")
    from atlaseval import token_count as counter
    from atlaseval.storage import sha

    tokenizer = tk.Tokenizer(tk.models.WordLevel({"[UNK]": 0, "atlas": 1}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = tk.pre_tokenizers.Whitespace()
    tokenizer.enable_truncation(max_length=5)
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    monkeypatch.setattr(counter, "SHA256", sha(path.read_bytes()))
    monkeypatch.setenv("ATLAS_EVAL_V4_TOKENIZER", str(path))
    estimate = counter.estimator("deepseek-v4")
    small = estimate(data())
    large = estimate(data(tools=[{"name": "run", "description": "atlas " * 1000}]))
    assert large - small >= 1050 and large < 1500


@pytest.mark.parametrize("settles,expected", [(True, 200), (False, 403)])
def test_chat_waits_for_global_reservation_and_rechecks_budget(monkeypatch, settles, expected):
    from atlaseval import gateway

    # The full-window reservation is 0.00216, the actual completion costs 0.00003216.
    shared = ledger(run_cost=0.0022 if settles else 0.00217)
    first, second = meter(shared), meter(shared)
    entered = threading.Event()
    queued = threading.Event()
    release = threading.Event()
    original = gateway.mock_completion
    wait = shared.settled.wait

    def observe(timeout):
        queued.set()
        return wait(timeout)

    def pause(body):
        entered.set()
        assert release.wait(3)
        return original(body)

    monkeypatch.setattr(shared.settled, "wait", observe)
    monkeypatch.setattr(gateway, "mock_completion", pause)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(first.chat, data())
        assert entered.wait(2)
        b = pool.submit(second.chat, data())
        try:
            assert queued.wait(2)
            assert not b.done() and second.held == 0
        finally:
            release.set()
        assert a.result()[0] == 200 and b.result()[0] == expected
    assert shared.spent <= shared.config.run_cost and shared.held == pytest.approx(0)
    if settles:
        assert second.blocked is None and second.counts["model"] == 1
        assert [s.name for s in second.trace if s.kind == "budget"] == ["reservation_wait"]
    else:
        assert second.counts["model"] == 0 and second.blocked == "run_cost"


def test_queued_request_expires_or_stops_when_usage_unknown():
    import time

    shared = ledger(run_cost=0.0022)
    assert meter(shared).admit(data()) is not None
    trial = meter(shared)
    trial.deadline = time.monotonic() + 0.025
    assert trial.chat(data())[0] == 403 and trial.blocked == "time"
    shared.uncertain = True
    other = meter(shared)
    assert other.chat(data())[0] == 403 and other.trace[-1].name == "usage_unknown"
    assert other.held == 0 and other.tokens == 0


def test_isolation_keeps_failed_meter_closed_and_never_waits_on_a_permanent_hold():
    shared = Ledger(ledger(run_cost=0.003).config, isolate_usage=True)
    first = meter(shared)
    shared.held = shared.quarantined = shared.reservation(20)
    shared.uncertain = first.uncertain = True
    assert first.chat(data())[0] == 403
    assert first.blocked == "usage_unknown"
    other = meter(shared)
    assert other.chat(data())[0] == 403
    assert other.blocked == "usage_unknown"
    assert shared.held == shared.quarantined and shared.spent == 0


def test_isolation_never_ignores_unbounded_or_excess_usage():
    with pytest.raises(ValueError, match="cap"):
        Ledger(ledger().config, isolate_usage=True)
    shared = Ledger(ledger(run_cost=5).config, isolate_usage=True)
    shared.uncertain = shared.hard_stop = True
    shared.held = shared.quarantined = shared.reservation(20)
    assert meter(shared).chat(data())[0] == 403
