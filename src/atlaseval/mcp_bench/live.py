"""Opt-in model path. Only the local AtlasEval meter may contact the provider."""

from __future__ import annotations

import asyncio
import os
from collections import Counter

from ..budget import inspect_account, reserve
from ..domain import Agent, GatewayConfig, Limits
from ..gateway import Ledger, Meter, serve

ACCOUNT = "atlas-eval"
MODEL = "deepseek-flash"
CAP_CNY = 5
ENDPOINT = "https://api.deepseek.com"


def config():
    # Same conservative accounting as configs/p0.yaml. The standalone lab needs
    # no downloaded tokenizer and bounds this smaller task by bytes.
    return GatewayConfig(
        provider="openai",
        budget_account=ACCOUNT,
        currency="CNY",
        run_cost=CAP_CNY,
        input_per_million=2,
        cached_per_million=0.04,
        output_per_million=8,
        max_output=8192,
        context_window=1048576,
        token_estimator="bytes",
        thinking="enabled",
        reasoning_effort="high",
    )


def preflight():
    """Local read only. A successful result never substitutes for reserve()."""
    cfg = config()
    reasons = []
    if not os.environ.get(cfg.key_env):
        reasons.append("missing_provider_key")
    if os.environ.get(cfg.url_env, ENDPOINT).rstrip("/") not in (ENDPOINT, ENDPOINT + "/v1"):
        reasons.append("unsupported_provider_origin")
    status = {
        "mode": "deepseek",
        "model": MODEL,
        "thinking": cfg.thinking,
        "reasoning_effort": cfg.reasoning_effort,
        "cap_cny": CAP_CNY,
        "provider_requests": 0,
        "charged_cny": 0,
    }
    try:
        budget = inspect_account(ACCOUNT)
    except ValueError:
        reasons.append("missing_shared_account")
    else:
        held = sum(row["status"] == "uncertain" for row in budget["pending"])
        if budget["provider"] != cfg.provider or budget["currency"] != cfg.currency:
            reasons.append("incompatible_shared_account")
        else:
            status.update(
                shared_limit_cny=budget["limit"],
                shared_held_cny=budget["reserved"],
                uncertain_reservations=held,
            )
            if held:
                reasons.append("unsettled_prior_usage")
            if budget["remaining"] < CAP_CNY:
                reasons.append("insufficient_shared_budget")
    return {**status, "ready": not reasons, "blockers": reasons}


def require_ready():
    status = preflight()
    if not status["ready"]:
        raise ValueError("MCP live preflight blocked (" + ", ".join(status["blockers"]) + ")")


def new_meter():
    agent = Agent(
        name="atlas-mcp",
        kind="atlas",
        mode="planned_dag",
        limits=Limits(requests=20, tokens=100000),
    )
    return Meter(Ledger(config()), agent, model=MODEL, timeout=300)


async def drive(lab, root, meter, *, transport=None):
    import httpx
    from atlasos.integrations.deepseek import DeepSeekAdapter
    from openai import AsyncOpenAI

    from .agent import exercise

    roles = Counter()
    # Never give the SDK the provider key or let a proxy receive the loopback token.
    async with AsyncOpenAI(
        api_key=meter.key,
        base_url=meter.url,
        max_retries=0,
        timeout=120,
        http_client=httpx.AsyncClient(trust_env=False, transport=transport),
    ) as client:

        def factory(node):
            def observed(_):
                roles[node] += 1

            return DeepSeekAdapter(
                client=client, model=MODEL, on_call=observed, require_reported_usage=True
            )

        async with asyncio.timeout(300):
            value, note = await exercise(lab, root, MODEL, factory)
    return value, note, dict(roles)


def provider_receipt(meter, roles):
    receipts = [
        s
        for s in meter.trace
        if s.kind == "model" and s.status == "ok" and s.sent is not None and s.received is not None
    ]
    return {
        "source": meter.cfg.provider,
        "thinking": meter.cfg.thinking,
        "reasoning_effort": meter.cfg.reasoning_effort,
        "requests": meter.counts["model"],
        "reported": len(receipts),
        "reasoning_observed": sum(s.reasoning_observed is True for s in receipts),
        "tokens": meter.tokens,
        "cost_cny": round(meter.cost, 10),
        "roles": roles,
        "settled": not (
            meter.blocked
            or meter.uncertain
            or meter.pending
            or meter.ledger.paused
            or meter.providers_failed
            or abs(meter.ledger.held) > 1e-10
        )
        and meter.closed
        and meter.cost <= CAP_CNY,
    }


def run_live(lab, root):
    require_ready()
    meter = new_meter()
    with reserve(meter.ledger, "mcp-" + lab.session), serve(meter):
        value, note, roles = asyncio.run(drive(lab, root, meter))
    value["provider"] = provider_receipt(meter, roles)
    if not value["provider"]["settled"]:
        note = None
    return value, note
