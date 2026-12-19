"""Two opt-in transports for the calibration script. Preflight never opens a socket."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, TypeAdapter, model_validator

from .. import budget
from ..domain import Agent, GatewayConfig, Limits, Name
from ..external.protocol import parse
from ..gateway import Ledger, Meter
from ..storage import fingerprint
from .common import Digest, Strict


class Local(Strict):
    provider: Literal["llama.cpp"]
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")
    threads: int = Field(ge=1, le=256)
    seed: int = Field(ge=0, le=2147483647)
    reasoning_budget: int = Field(ge=1, le=8192)
    max_output: int = Field(ge=128, le=16384)
    weights_sha256: Digest | None = None
    server_sha256: Digest | None = None

    @model_validator(mode="after")
    def headroom(self):
        if self.reasoning_budget + 128 > self.max_output:
            raise ValueError("leave at least 128 final tokens after thinking")
        return self


class DeepSeek(Strict):
    provider: Literal["deepseek"]
    model: Literal["deepseek-flash"]
    budget_account: Name
    run_cap_cny: float = Field(gt=0)
    input_per_million: float = Field(gt=0)
    cached_per_million: float = Field(ge=0)
    output_per_million: float = Field(gt=0)
    max_output: int = Field(ge=128, le=16384)

    def gateway(self):
        return GatewayConfig(
            provider="openai",
            currency="CNY",
            budget_account=self.budget_account,
            run_cost=self.run_cap_cny,
            input_per_million=self.input_per_million,
            cached_per_million=self.cached_per_million,
            output_per_million=self.output_per_million,
            context_window=1048576,
            max_output=self.max_output,
            thinking="enabled",
            reasoning_effort="high",
            token_estimator="bytes",
        )


Config = TypeAdapter(Local | DeepSeek)


class Assets(Strict):
    server_sha256: Digest
    weights_sha256: Digest
    libraries_sha256: Digest


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inspect_assets(server, weights):
    libs = {
        p.name: _digest(p)
        for p in sorted(server.resolve().parent.glob("lib*.so*"))
        if p.is_file() and not p.is_symlink()
    }
    return Assets(
        server_sha256=_digest(server),
        weights_sha256=_digest(weights),
        libraries_sha256=fingerprint(libs),
    )


def preflight(cfg, server, weights):
    blockers = []
    if isinstance(cfg, Local):
        if not hasattr(socket, "AF_UNIX"):
            blockers.append("unix_sockets_unavailable")
        if not server or not server.is_file() or not os.access(server, os.X_OK):
            blockers.append("trusted_llama_server_required")
        if not weights or not weights.is_file():
            blockers.append("local_gguf_required")
        assets = inspect_assets(server, weights) if not blockers else None
        if assets:
            for field in ("server_sha256", "weights_sha256"):
                expected = getattr(cfg, field)
                if expected and expected != getattr(assets, field):
                    blockers.append(field + "_mismatch")
        return assets, blockers
    if server or weights:
        raise ValueError("--server and --weights are only for llama.cpp")
    if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
        blockers.append("missing_api_key")
    if os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/") not in {
        "https://api.deepseek.com",
        "https://api.deepseek.com/v1",
    }:
        blockers.append("unexpected_provider_url")
    ledger = Ledger(cfg.gateway())
    if ledger.reservation(cfg.max_output) > cfg.run_cap_cny:
        blockers.append("cap_below_one_request_reservation")
    try:
        account = budget.inspect_account(cfg.budget_account)
    except ValueError:
        blockers.append("missing_or_unreadable_budget")
    else:
        if account["currency"] != "CNY" or account["provider"] != "openai":
            blockers.append("incompatible_account")
        if any(item["status"] == "uncertain" for item in account["pending"]):
            blockers.append("unsettled_prior_usage")
        if account["remaining"] < cfg.run_cap_cny:
            blockers.append("insufficient_shared_budget")
    return None, blockers


class _Unix(HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def _request(path, token, endpoint, body=None, timeout=180):
    client = _Unix(path, timeout)
    try:
        client.request(
            "GET" if body is None else "POST",
            endpoint,
            body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        r = client.getresponse()
        if r.status != 200:
            raise ValueError("local engine rejected the request")
        payload = r.read(2**20 + 1)
        if len(payload) > 2**20:
            raise ValueError("oversized engine response")
        return payload
    finally:
        client.close()


@contextmanager
def local(cfg, server, weights):
    """Run only an explicitly supplied, trusted local binary. No inherited provider keys."""
    binary = server.resolve()
    with TemporaryDirectory(prefix="ae-judge-") as d:
        root = Path(d)
        path = root / "engine.sock"
        key = root / "access"
        token = secrets.token_urlsafe(36)
        key.write_text(token + "\n")
        key.chmod(0o600)
        cmd = [
            binary,
            "-m",
            weights.resolve(),
            "--alias",
            cfg.model,
            "--host",
            path,
            "--api-key-file",
            key,
            "--offline",
            "--no-webui",
            "--log-disable",
            "--jinja",
            "--threads",
            str(cfg.threads),
            "--threads-batch",
            str(cfg.threads),
            "--ctx-size",
            "32768",
            "--parallel",
            "1",
            "--n-gpu-layers",
            "0",
            "--reasoning",
            "on",
            "--reasoning-effort",
            "high",
            "--reasoning-format",
            "deepseek",
            "--reasoning-budget",
            str(cfg.reasoning_budget),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=binary.parent,
            env={"HOME": d, "PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(binary.parent)},
        )
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise ValueError("local engine exited before startup")
                if path.is_socket():
                    try:
                        _request(path, token, "/health", timeout=2)
                        break
                    except (OSError, ValueError, HTTPException):
                        pass
                time.sleep(0.25)
            else:
                raise ValueError("local engine startup timed out")
            models = parse(_request(path, token, "/v1/models"))
            if cfg.model not in {v["id"] for v in models["data"]}:
                raise ValueError("local model alias mismatch")

            def chat(body):
                reply = _request(path, token, "/v1/chat/completions", body)
                if token.encode() in reply:
                    raise ValueError("invalid local response")
                return reply

            yield chat, None, None
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


@contextmanager
def paid(cfg, count, purpose):
    ledger = Ledger(cfg.gateway())
    agent = Agent(name="calibration", kind="chat", limits=Limits(requests=count))
    with budget.reserve(ledger, purpose) as reservation:

        def chat(body):
            # One fresh conversation per item, one ledger for the full study.
            meter = Meter(ledger, agent, cfg.model, 180)
            status, raw = meter.chat(body)
            if status != 200 or ledger.uncertain or ledger.held or meter.returned != {cfg.model}:
                raise ValueError("provider, identity, budget or usage check failed")
            if os.environ["DEEPSEEK_API_KEY"].encode() in raw:
                raise ValueError("invalid provider response")
            return raw

        yield chat, ledger, reservation
