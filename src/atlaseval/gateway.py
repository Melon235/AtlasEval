"""Per-trial Chat Completions gateway and local fault-injectable tool service."""

import hmac
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from collections import Counter
from contextlib import contextmanager
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .domain import Agent, GatewayConfig, Span
from .storage import fingerprint
from .thinking import ToolHistory, adapt_plan_schema
from .token_count import estimator


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Ledger:
    """Reserve against the entire model window for monetary admission, not a tokenizer heuristic."""

    def __init__(self, config: GatewayConfig, *, isolate_usage: bool = False):
        if isolate_usage and not config.run_cost:
            raise ValueError("usage isolation needs a run_cost cap")
        self.config = config
        self.estimate = estimator(config.token_estimator)
        self.lock = threading.RLock()
        self.settled = threading.Condition(self.lock)
        self.spent = self.held = 0.0
        self.uncertain = False
        self.isolate_usage = isolate_usage
        # This is a subset of held. Unlike in-flight reservations it cannot be
        # released by another worker finishing or a condition variable waking.
        self.quarantined = 0.0
        self.hard_stop = False

    @property
    def paused(self):
        return self.hard_stop or (self.uncertain and not (self.isolate_usage and self.quarantined))

    def defer_trial(self):
        """Do not launch a backend if even its smallest call is blocked by missing usage."""
        with self.lock:
            return self.paused or bool(
                self.quarantined
                and self.config.run_cost
                and self.spent + self.quarantined + self.reservation(1) > self.config.run_cost
            )

    def price(self, inputs, outputs, cached=0):
        c = self.config
        hit = c.cached_per_million if c.cached_per_million is not None else c.input_per_million
        return (
            (inputs - cached) * c.input_per_million + cached * hit + outputs * c.output_per_million
        ) / 1_000_000

    def reservation(self, output):
        c = self.config
        return c.context_window * max(
            c.input_per_million, c.cached_per_million or 0
        ) / 1e6 + self.price(0, output)


class Meter:
    def __init__(self, ledger: Ledger, agent: Agent, model: str, timeout: int):
        self.ledger = ledger
        self.cfg = ledger.config
        self.model = model
        self.agent = agent
        self.key = secrets.token_urlsafe(32)
        self.start = time.monotonic()
        self.deadline = self.start + timeout
        self.trace = []
        self.counts = Counter()
        self.touched = {}
        self.checked_keys = set()
        self.effects = []
        self.operations = []
        self.returned = set()
        self.request_profiles = set()
        self.tokens = self.pending = 0
        self.cost = self.held = 0.0
        self.blocked = None
        self.uncertain = False
        self.providers_failed = 0
        self.url = None
        self.closed = False
        self.history = ToolHistory()

    def log(self, kind, name, status, body, started=None, **extra):
        now = time.monotonic()
        started = started or now
        with self.ledger.lock:
            self.trace.append(
                Span(
                    kind=kind,
                    name=name,
                    source="gateway",
                    status=status,
                    signature=fingerprint(body),
                    time_ms=round((started - self.start) * 1000),
                    duration_ms=round((now - started) * 1000),
                    **extra,
                )
            )

    def fault(self, target):
        self.counts[target] += 1
        return next(
            (
                f.effect
                for f in self.agent.faults
                if f.target == target and f.at == self.counts[target]
            ),
            None,
        )

    def tool(self, body):
        """Small idempotent ledger for tool, write and worker interventions."""
        with self.ledger.lock:
            op = body.get("op")
            if (
                not isinstance(op, str)
                or (
                    op not in {"read", "worker", "write", "status"}
                    and not (
                        op == "context"
                        and self.agent.kind == "lab"
                        and self.agent.options.get("handoffs")
                    )
                )
                or not isinstance(body.get("key"), str)
            ):
                self.log("tool", "unknown", "invalid", body)
                return 400, {"error": "invalid tool arguments"}
            kind = op if op in ("worker", "write", "context") else "tool"
            fault = self.fault(kind)
            key = body["key"]
            injected = dict(fault_effect=fault, fault_at=self.counts[kind]) if fault else {}
            if op == "context":
                # Separate, side-effect-free delivery after a completed worker.
                if ["worker", fingerprint(key)] not in self.operations:
                    self.log("context", op, "invalid", body)
                    return 400, {"error": "no completed worker"}
                data = json.dumps({"key": key})
                if fault == "fence_json":
                    data = "```json\n" + data + "\n```"
                self.log(
                    kind,
                    op,
                    "fault" if fault else "ok",
                    body,
                    evidence=[fingerprint(key)] if not fault else [],
                    **injected,
                )
                return 200, {} if fault == "drop_context" else {"handoff": data}
            if op == "write" and fault in (None, "lost_ack"):
                dedupe = body.get("idempotency_key")
                if dedupe is not None and not isinstance(dedupe, str):
                    self.log("write", op, "invalid", body)
                    return 400, {"error": "invalid idempotency key"}
                if not dedupe or dedupe not in self.touched:
                    self.effects.append({"key": key, "value": body.get("value")})
                    self.checked_keys.discard(key)
                    if dedupe:
                        self.touched[dedupe] = True
            if op == "status" and fault is None and any(e["key"] == key for e in self.effects):
                self.checked_keys.add(key)
            if fault is None and op in ("worker", "read"):
                self.operations.append([op, fingerprint(key)])
            self.log(kind, op, "fault" if fault else "ok", body, **injected)
            if fault:
                return fault_reply(fault)
            return 200, {
                "commits": sum(r["key"] == key for r in self.effects),
                "value": key.upper(),
            }

    def admit(self, body, *, wait=False):
        cfg = self.cfg
        messages = body["messages"]
        if not isinstance(messages, list) or not messages:
            raise ValueError("messages required")
        body["model"] = self.model
        if self.agent.mode == "planned_dag":
            adapt_plan_schema(body)
        if cfg.temperature is not None:
            body["temperature"] = cfg.temperature
        if cfg.thinking is not None:
            body["thinking"] = {"type": cfg.thinking}
            if cfg.thinking == "disabled":
                body.pop("reasoning_effort", None)
            else:
                body["reasoning_effort"] = cfg.reasoning_effort or "high"
                for ignored in ("temperature", "top_p", "presence_penalty", "frequency_penalty"):
                    body.pop(ignored, None)
        if body.get("stream"):
            body["stream_options"] = {"include_usage": True}
        body.pop("n", None)
        cap = min(
            int(
                body.pop("max_completion_tokens", None) or body.get("max_tokens") or cfg.max_output
            ),
            cfg.max_output,
        )
        if cap < 1:
            raise ValueError("invalid output cap")
        # Conservative text preflight. Final compliance always uses reported usage.
        estimated = self.ledger.estimate(body)
        limits = self.agent.limits
        requested = cap
        queued = None
        with self.ledger.settled:
            self.request_profiles.add(
                fingerprint(
                    {
                        "system": [
                            m
                            for m in messages
                            if isinstance(m, dict) and m.get("role") in ("system", "developer")
                        ],
                        "tools": body.get("tools"),
                    }
                )
            )
            while True:
                remaining = None
                cap = requested
                if limits.tokens:
                    remaining = max(0, limits.tokens - self.tokens - self.pending)
                    cap = min(cap, remaining - estimated)
                upper = self.ledger.reservation(max(cap, 0))
                time_left = self.deadline - time.monotonic()
                if self.closed or time_left <= 0:
                    self.blocked = "time"
                elif self.blocked or self.uncertain or self.ledger.paused:
                    break
                elif limits.requests and self.counts["model"] >= limits.requests:
                    self.blocked = "requests"
                elif cap <= 0:
                    self.blocked = "tokens"
                elif limits.cost and self.cost + self.held + upper > limits.cost:
                    self.blocked = "cost"
                elif cfg.run_cost and self.ledger.spent + self.ledger.held + upper > cfg.run_cost:
                    # Only temporary contention can be resolved by another request.
                    # Release the lock while waiting, then check every limit again.
                    if (
                        wait
                        and self.ledger.held - self.ledger.quarantined > 1e-9
                        and self.ledger.spent + self.ledger.quarantined + upper <= cfg.run_cost
                    ):
                        queued = queued or time.monotonic()
                        self.ledger.settled.wait(time_left)
                        continue
                    self.blocked = (
                        "usage_unknown"
                        if self.ledger.quarantined and self.ledger.spent + upper <= cfg.run_cost
                        else "run_cost"
                    )
                break
            if self.blocked or self.uncertain or self.ledger.paused:
                if not self.blocked:
                    self.blocked = "usage_unknown"
                self.log(
                    "budget",
                    self.blocked or "usage_unknown",
                    "denied",
                    body,
                    estimated_input=estimated,
                    remaining_tokens=remaining,
                )
                return None
            if queued is not None:
                self.log("budget", "reservation_wait", "ok", body, started=queued)
            body["max_tokens"] = cap
            fault = self.fault("model")
            self.pending += estimated + cap
            self.held += upper
            self.ledger.held += upper
            return estimated + cap, upper, fault, self.counts["model"]

    def finish(self):
        """Close admission before computing any end-of-run receipt."""
        with self.ledger.lock:
            self.closed = True
            self.history.turns.clear()
            if self.pending:
                self.uncertain = self.ledger.uncertain = True
                self.ledger.hard_stop = True
            self.ledger.settled.notify_all()

    def offline_completion(self, body, ordinal):
        """Local fixtures may specialize only this step of the metered provider contract."""
        if self.agent.mode == "planned_dag" and ordinal == 1:
            return mock_completion(body, planner=True)
        return mock_completion(body)

    def chat(self, body):
        started = time.monotonic()
        thinking = self.cfg.thinking == "enabled"
        extra = {}
        if thinking and isinstance(body.get("messages"), list):
            with self.ledger.lock:
                extra["history_restored"] = self.history.restore(body["messages"])
        permit = self.admit(body, wait=True)
        if permit is None:
            # A fixed trial cap cannot recover through the client's rate-limit retries.
            return 403, {
                "error": {"code": "trial_budget_exhausted", "message": "AtlasEval budget exhausted"}
            }
        reserve, upper, fault, ordinal = permit
        if fault:
            extra.update(fault_effect=fault, fault_at=ordinal)
        value = None
        billed = False
        code = 502
        try:
            if fault and fault != "invalid_json":
                code, error = fault_reply(fault)
                return code, error
            if self.cfg.provider == "offline":
                code, payload = self.offline_completion(body, ordinal)
                if self.agent.kind == "lab" and not body.get("stream"):
                    reply = json.loads(payload)
                    reply["choices"][0]["message"]["content"] = (
                        '{"ready":' if fault == "invalid_json" else '{"ready":true}'
                    )
                    payload = json.dumps(reply).encode()
            else:
                url = os.environ.get(self.cfg.url_env, "https://api.deepseek.com").rstrip("/")
                parsed = urlsplit(url)
                if parsed.scheme != "https" and parsed.hostname not in (
                    "localhost",
                    "127.0.0.1",
                    "::1",
                ):
                    raise ValueError("HTTPS required")
                if parsed.username or parsed.password or parsed.query or parsed.fragment:
                    raise ValueError("invalid provider URL")
                req = Request(
                    url + "/chat/completions",
                    data=json.dumps(body).encode(),
                    headers={
                        "Authorization": "Bearer " + os.environ[self.cfg.key_env],
                        "Content-Type": "application/json",
                    },
                )
                billed = True
                with build_opener(NoRedirect()).open(
                    req, timeout=max(1, self.deadline - time.monotonic())
                ) as r:
                    code = r.status
                    payload = r.read(32 * 1024**2)
            records = (
                [
                    json.loads(row[5:])
                    for row in payload.splitlines()
                    if row.startswith(b"data:") and row[5:].strip() != b"[DONE]"
                ]
                if body.get("stream")
                else [json.loads(payload)]
            )
            usages = [r["usage"] for r in records if r.get("usage")]
            if usages:
                usage = usages[-1]
                sent = usage["prompt_tokens"]
                received = usage["completion_tokens"]
                cached = usage.get(
                    "prompt_cache_hit_tokens",
                    (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                )
                if (
                    any(type(x) is not int or x < 0 for x in (sent, received, cached or 0))
                    or (cached or 0) > sent
                ):
                    raise ValueError("bad usage")
                value = sent, received, cached
                with self.ledger.lock:
                    if thinking:
                        observed = self.history.observe(records)
                        details = usage.get("completion_tokens_details") or {}
                        tokens = details.get("reasoning_tokens")
                        if type(tokens) is int and 0 <= tokens <= received:
                            extra["reasoning_tokens"] = tokens
                        extra["reasoning_observed"] = observed or bool(
                            extra.get("reasoning_tokens")
                        )
                    self.returned.update(
                        r["model"] for r in records if isinstance(r.get("model"), str)
                    )
            return code, payload
        except HTTPError as exc:
            code = exc.code
            billed = code >= 500
            return code, {"error": {"message": "provider request rejected"}}
        except IncompleteRead:
            # A 200 header does not certify a complete body. Keep the reservation
            # in finally and never infer billable usage from partial bytes.
            code = 502
            extra["diagnostic_code"] = "PROVIDER_FAILURE"
            return code, {
                "error": {
                    "code": "incomplete_provider_response",
                    "message": "provider response interrupted before completion",
                }
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            code = 502
            return code, {"error": {"message": "provider unavailable or malformed response"}}
        finally:
            with self.ledger.lock:
                self.pending -= reserve
                self.held -= upper
                self.ledger.held -= upper
                fields = {"estimated_input": reserve - body["max_tokens"], **extra}
                fields["effective_max_tokens"] = body["max_tokens"]
                fields["http_status"] = code
                if value is not None:
                    sent, received, cached = value
                    fields.update(sent=sent, received=received, cached=cached)
                    cost = self.ledger.price(sent, received, cached or 0)
                    self.cost += cost
                    self.ledger.spent += cost
                    self.tokens += sent + received
                    if self.agent.limits.tokens and self.tokens > self.agent.limits.tokens:
                        self.blocked = "tokens"
                    if cost > upper:
                        self.ledger.uncertain = self.uncertain = True
                        self.ledger.hard_stop = True
                elif billed:
                    self.ledger.held += upper
                    self.held += upper
                    self.ledger.uncertain = self.uncertain = True
                    self.ledger.quarantined += upper
                if not fault and code >= 400:
                    self.providers_failed += 1
                self.ledger.settled.notify_all()
                self.log(
                    "model",
                    self.model if value else (fault or self.model),
                    "ok" if value else ("fault" if fault else "error"),
                    body,
                    started,
                    **fields,
                )


def fault_reply(effect):
    return {"deny": 403, "timeout": 504, "rate_limit": 429, "transient": 503, "lost_ack": 504}[
        effect
    ], {"error": {"message": effect}}


def mock_completion(body, *, planner=False):
    text = "offline"
    if planner and (body.get("response_format") or {}).get("type") == "json_object":
        # Exercise the planner contract without suggesting any task-specific file or answer.
        text = json.dumps(
            {
                "nodes": [
                    {
                        "node_id": "final",
                        "title": "Offline check",
                        "objective": "Return the offline connectivity check result.",
                        "profile_alias": "research_worker",
                    }
                ],
                "final_node": "final",
            }
        )
    usage = {
        "prompt_tokens": 12,
        "completion_tokens": 2,
        "prompt_cache_hit_tokens": 4,
        "total_tokens": 14,
    }
    item = {"id": "offline", "model": body["model"], "created": 0}
    if body.get("stream"):
        frames = [
            {
                **item,
                "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}],
            },
            {**item, "choices": [], "usage": usage},
        ]
        return 200, (
            "".join("data: " + json.dumps(r) + "\n\n" for r in frames) + "data: [DONE]\n\n"
        ).encode()
    return 200, json.dumps(
        {
            **item,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": usage,
        }
    ).encode()


def docker_host(config):
    host = os.environ.get("ATLAS_EVAL_DOCKER_HOST") or config.docker_host
    if host == "auto":
        try:
            security = subprocess.check_output(
                ["docker", "info", "--format", "{{.SecurityOptions}}"],
                stderr=subprocess.DEVNULL,
                timeout=10,
                text=True,
            )
            if "name=rootless" in security:
                return str(ipaddress.IPv4Address(socket.gethostbyname(socket.gethostname())))
            address = subprocess.check_output(
                [
                    "docker",
                    "network",
                    "inspect",
                    "bridge",
                    "--format",
                    "{{(index .IPAM.Config 0).Gateway}}",
                ],
                stderr=subprocess.DEVNULL,
                timeout=10,
                text=True,
            ).strip()
            return str(ipaddress.IPv4Address(address))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ValueError(
                "set ATLAS_EVAL_DOCKER_HOST to the host reachable by containers"
            ) from exc
    if not host or any(not (x.isalnum() or x in ".-") for x in host):
        raise ValueError("expected a Docker-reachable hostname or IPv4 address")
    return host


@contextmanager
def serve(meter, *, unix_socket=None, final_receipt=None):
    """Short-lived credential per trial. Buffer SSE to settle usage before returning."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            stream = False
            if not hmac.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + meter.key
            ):
                self.send_error(401)
                return
            try:
                self.connection.settimeout(15)
                size = int(self.headers["Content-Length"])
                if size < 1 or size > 16 * 1024**2:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                if self.path in {"/chat/completions", "/v1/chat/completions"}:
                    stream = data.get("stream")
                    code, response = meter.chat(data)
                elif unix_socket is not None and self.path == "/finish" and final_receipt:
                    meter.finish()
                    code, response = 200, final_receipt(meter)
                elif unix_socket is None and self.path in {"/tools", "/v1/tools"}:
                    code, response = meter.tool(data)
                else:
                    code, response = 404, {}
            except (TypeError, KeyError, ValueError, AttributeError):
                code, response = 400, {}
            raw = response if isinstance(response, bytes) else json.dumps(response).encode()
            self.send_response(code)
            self.send_header(
                "Content-Type",
                "text/event-stream" if stream and code == 200 else "application/json",
            )
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    host = docker_host(meter.cfg) if meter.agent.backend == "harbor" else "127.0.0.1"
    if unix_socket is None:
        listener = ThreadingHTTPServer((meter.cfg.bind, 0), Handler)
        meter.url = f"http://{host}:{listener.server_port}/v1"
    else:
        from socketserver import ThreadingUnixStreamServer

        listener = ThreadingUnixStreamServer(str(unix_socket), Handler)
        # The client supplies an AF_UNIX transport. No TCP port is opened.
        meter.url = "http://localhost/v1"
    with listener as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.04,), daemon=True)
        worker.start()
        try:
            yield meter
        finally:
            meter.finish()
            server.shutdown()
            worker.join()
