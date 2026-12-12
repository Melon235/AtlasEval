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
    assert trial.chat(data())[0] == 429 and trial.blocked == "requests"
    assert "private content" not in str(trial.trace)
    for opts in [{"tokens": 10}, {"cost": 0.001}]:
        current = meter(**opts)
        assert current.chat(data())[0] == 429 and current.tokens == 0
        assert current.blocked in opts
    expired = meter()
    expired.deadline = 0
    assert expired.chat(data())[0] == 429 and expired.blocked == "time"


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
    assert m.closed and m.chat(data())[0] == 429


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
            assert meter(billing).chat(data())[0] == 429
            assert len(seen) == 1 and seen[0][1] == "Bearer test-only"
            assert seen[0][0]["model"] == "pinned" and "test-only" not in str(first.trace)
        finally:
            server.shutdown()
            worker.join()
