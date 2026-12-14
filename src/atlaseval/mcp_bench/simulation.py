"""Local, synthetic Chat Completions fixture for exercising the actual provider adapter."""

from __future__ import annotations

import asyncio
import json

from ..domain import Agent, GatewayConfig, Limits
from ..gateway import Ledger, Meter, serve
from .live import MODEL, drive, provider_receipt
from .protocol import encode


def _text(message):
    value = message.get("content") or ""
    if isinstance(value, list):
        return "\n".join(p.get("text", "") for p in value if isinstance(p, dict))
    return value


def reply(body):
    from anycode.types import LLMMessage, TextBlock

    from .agent import REQUESTS, combine_inputs, proposal

    if (
        body.get("model") != MODEL
        or body.get("thinking") != {"type": "enabled"}
        or body.get("reasoning_effort") != "high"
        or body.get("stream")
    ):
        raise ValueError("unexpected provider configuration")
    messages = body["messages"]
    tools = {t["function"]["name"] for t in body.get("tools", [])}
    text = "\n".join(_text(m) for m in messages if m["role"] == "user")
    result = {"role": "assistant", "reasoning_content": "offline-fixture-marker"}
    if messages[-1]["role"] == "tool":
        # The real gateway must preserve or restore the opaque tool-turn field.
        if not any(
            m["role"] == "assistant"
            and m.get("tool_calls")
            and m.get("reasoning_content") == "offline-fixture-marker"
            for m in messages
        ):
            raise ValueError("incomplete simulated tool history")
        value = json.loads(_text(messages[-1]))
    elif tools.intersection({"mcp_lab_calculator", "mcp_lab_search_docs"}):
        ((tool, args),) = [
            (tool, args)
            for tool, args in REQUESTS.values()
            if "mcp_lab_" + tool in tools and args["rid"] in text
        ]
        result.update(
            content=None,
            tool_calls=[
                {
                    "type": "function",
                    "id": "sim-" + args["rid"],
                    "function": {"name": "mcp_lab_" + tool, "arguments": encode(args).decode()},
                }
            ],
        )
        return result
    elif (
        "dag_calc" in text
        and "dag_doc" in text
        and "stamp" in text
        and "answer" in text
        and not tools
        and "Plan exactly" not in text
    ):
        value = combine_inputs([LLMMessage(role="user", content=[TextBlock(text=text)])])
    else:
        value = proposal()
    result["content"] = encode(value).decode()
    return result


class LocalMeter(Meter):
    def __init__(self):
        cfg = GatewayConfig(
            provider="offline",
            input_per_million=0,
            output_per_million=0,
            thinking="enabled",
            reasoning_effort="high",
            max_output=8192,
        )
        agent = Agent(
            name="fixture-mcp",
            kind="atlas",
            mode="planned_dag",
            limits=Limits(requests=8, tokens=100000),
        )
        super().__init__(Ledger(cfg), agent, model=MODEL, timeout=120)

    def offline_completion(self, body, ordinal):
        message = reply(body)
        return 200, encode(
            {
                "id": "simulated-" + str(ordinal),
                "object": "chat.completion",
                "created": 0,
                "model": MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if "tool_calls" in message else "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 64,
                    "completion_tokens": 32,
                    "total_tokens": 96,
                    "prompt_cache_hit_tokens": 0,
                    "prompt_cache_miss_tokens": 64,
                    "completion_tokens_details": {"reasoning_tokens": 4},
                },
            }
        )


def run_simulated(lab, root):
    meter = LocalMeter()
    with serve(meter):
        value, note, roles = asyncio.run(drive(lab, root, meter))
    value["mode"] = "simulated"
    value["provider"] = provider_receipt(meter, roles)
    return value, note if value["provider"]["settled"] else None
