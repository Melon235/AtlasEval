"""Broker untrusted evidence and metered execution; redact gateway credentials."""

import os
import subprocess
from dataclasses import replace
from importlib.metadata import entry_points

from . import atlasbench
from .domain import Execution, Span
from .gateway import Meter, serve
from .ports import InfrastructureError, Response
from .storage import fingerprint


def authorize(exp, live, allow_command, backends):
    if (exp.gateway and exp.gateway.provider == "openai") or any(a.live for a in exp.agents):
        key = exp.gateway.key_env if exp.gateway else "DEEPSEEK_API_KEY"
        if not (live and os.environ.get(key, "").strip()):
            raise ValueError("live requires --live and " + key)
        if not exp.gateway:
            raise ValueError("paid runs require a gateway with prices and a run budget")
        if any(a.kind == "atlas" for a in exp.agents):
            import socket
            from urllib.parse import urlsplit

            from .adapters.atlas_host import endpoint

            protocol, host = endpoint()
            url = urlsplit(protocol + "://" + host)
            with socket.create_connection((url.hostname, url.port), timeout=5):
                pass
        if any(a.backend == "harbor" for a in exp.agents) and exp.gateway.bind == "127.0.0.1":
            raise ValueError("Harbor requires a Docker-reachable gateway bind and docker_host")
    for a in exp.agents:
        positions = {(r.target, r.at) for r in a.faults}
        for t in exp.tasks:
            rules = exp.task_faults.get(t, atlasbench.intervention(t))
            if any((r.target, r.at) in positions for r in rules):
                raise ValueError("overlapping agent and task fault schedules")
        if a.backend in ("command", "http") or a.backend not in backends:
            if not allow_command:
                raise ValueError(
                    "approve a trusted executable, endpoint or plugin with --allow-command"
                )
        if a.backend not in backends:
            entries = entry_points(group="atlaseval.backends", name=a.backend)
            if len(entries) != 1:
                raise ValueError("unknown or ambiguous agent plugin " + a.backend)
            backends[a.backend] = next(iter(entries)).load()
        if a.backend == "lab" and exp.gateway.provider != "offline":
            raise ValueError("lab is offline-only")
        if a.backend == "http" and a.endpoint_env not in os.environ:
            raise ValueError(f"missing {a.endpoint_env}")


def dispatch(req, backend, ledger):
    if not ledger:
        return backend(req), {}
    rules = atlasbench.intervention(req.task_id) if req.task_faults is None else req.task_faults
    agent = req.agent.model_copy(update={"faults": [*rules, *req.agent.faults]})
    meter = Meter(ledger, agent, req.model, req.timeout)
    if ledger.defer_trial():
        return Response(None, Execution.INFRA, note="previous usage unavailable"), {}
    if ledger.config.run_cost and ledger.spent >= ledger.config.run_cost:
        return Response(None, Execution.BUDGET, note="run_cost"), {}
    try:
        with serve(meter):
            result = backend(replace(req, base_url=meter.url, token=meter.key))
    except subprocess.TimeoutExpired:
        result = Response(None, Execution.TIMEOUT, note="agent deadline")
    except (InfrastructureError, OSError, KeyError, TypeError, AttributeError, ValueError) as e:
        result = Response(
            None,
            Execution.INFRA,
            note=str(e) if isinstance(e, InfrastructureError) else type(e).__name__,
        )
    req.spans.extend(meter.trace)
    service = {
        "currency": ledger.config.currency,
        "request_profiles_sha256": sorted(meter.request_profiles),
        "estimated_cost": None if meter.uncertain else round(meter.cost, 10),
        "operations": meter.operations,
        "effects": [fingerprint(e) for e in meter.effects],
        "write_keys": len({e["key"] for e in meter.effects}),
        "checked_write_keys": len(meter.checked_keys),
        "duplicate_effects": len(meter.effects) - len({e["key"] for e in meter.effects}),
        "fault_rules": [f.model_dump() for f in agent.faults],
        "usage_complete": not meter.uncertain,
        "reserved_unsettled": meter.held,
        "observed_requests": meter.counts["model"],
    }
    if meter.uncertain:
        result = replace(
            result,
            status=Execution.INFRA,
            note="provider usage missing; campaign stopped"
            if ledger.paused
            else "provider usage missing; trial isolated",
        )
    elif meter.blocked == "usage_unknown":
        result = replace(result, status=Execution.INFRA, note="blocked by unsettled usage")
    elif meter.blocked:
        result = replace(result, status=Execution.BUDGET, note="limit: " + meter.blocked)
    elif meter.providers_failed and not meter.returned:
        result = replace(result, status=Execution.INFRA, note="provider failed")
    elif result.status == Execution.COMPLETED and not meter.counts["model"]:
        result = replace(result, status=Execution.INFRA, note="no gateway model evidence")
    info = result.telemetry.model_copy(
        update={
            "requests": meter.counts["model"],
            "tokens": None if meter.uncertain else meter.tokens,
            "cost_usd": service["estimated_cost"] if ledger.config.currency == "USD" else None,
            "model": req.model,
            "returned_models": sorted(meter.returned) or None,
        }
    )
    return replace(result, telemetry=info), service


def normalize(slot, req, response, duration):
    root = Span(
        kind="agent",
        name=slot.agent,
        span_id=slot.id,
        time_ms=0,
        duration_ms=duration,
        source="host",
        status="ok" if response.status == Execution.COMPLETED else "error",
    )
    result = [root]
    for index, span in enumerate(req.spans):
        # Bridge-local graph identifiers are scoped to one trial.
        if span.source == "atlas-dag":
            span = span.model_copy(
                update={
                    "span_id": f"{slot.id}.{span.span_id}",
                    "parent": f"{slot.id}.{span.parent}" if span.parent else slot.id,
                }
            )
        result.append(
            span.model_copy(
                update={
                    "span_id": span.span_id or f"{slot.id}.{index + 1}",
                    "parent": span.parent or slot.id,
                }
            )
        )
    return result


def probe_docker(exp):
    """Reach the local tool adapter from Docker without a provider key."""
    import json

    from .gateway import Ledger
    from .grading import IMAGE

    agent = next((a for a in exp.agents if a.backend == "harbor"), None)
    if not agent or not exp.gateway:
        return
    cfg = exp.gateway.model_copy(update={"provider": "offline"})
    meter = Meter(Ledger(cfg), agent, exp.model, 30)
    client = """
import json,sys,urllib.request as http
url,token=json.load(sys.stdin)
req=http.Request(url+"/tools",data=b'{"op":"read","key":"probe"}',headers={"Authorization":"Bearer "+token})
with http.build_opener(http.ProxyHandler({})).open(req,timeout=5) as r:
    assert json.load(r)["value"]=="PROBE"
"""
    with serve(meter):
        try:
            subprocess.run(
                ["docker", "run", "--rm", "--pull", "never", "-i", IMAGE, "python", "-c", client],
                input=json.dumps([meter.url, meter.key]),
                text=True,
                capture_output=True,
                check=True,
                timeout=30,
            )
        except subprocess.SubprocessError as exc:
            raise ValueError(
                "Docker cannot reach gateway. Check verifier image and ATLAS_EVAL_DOCKER_HOST."
            ) from exc
        if not meter.operations:
            raise ValueError("Docker probe reached a different endpoint")
