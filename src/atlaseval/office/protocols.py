"""Two strict single-call wire adapters over one local tool contract."""

import json
from typing import Literal

from pydantic import Field

from ..calibration.common import Strict
from ..domain import Name
from ..external.protocol import parse
from .contract import ADAPTERS, MAX_CALLS, TOOLS, Delivery
from .world import Office


class RPC(Strict):
    jsonrpc: Literal["2.0"]
    id: Name | int
    method: Name
    params: dict = Field(default_factory=dict)


class Function(Strict):
    name: Name
    arguments: str = Field(max_length=32768)


class ToolCall(Strict):
    id: Name
    type: Literal["function"]
    function: Function


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def catalog(protocol):
    if protocol not in ADAPTERS:
        raise ValueError("unsupported office protocol")
    tools = []
    for name, (cls, description) in TOOLS.items():
        spec = cls.model_json_schema()
        if protocol == "chat":
            entry = dict(
                type="function", function=dict(name=name, description=description, parameters=spec)
            )
        else:
            entry = dict(method=name, description=description, params_schema=spec)
        tools.append(entry)
    return tools


def normalize_welcome(message):
    """Compare the actual public tool schemas, not just the task text or tool names."""
    protocol = message["adapter"]
    tools = []
    for spec in message["tools"]:
        if protocol == "chat" and spec["type"] == "function":
            tools.append(spec["function"])
        elif protocol == "jsonrpc":
            tools.append(
                dict(
                    name=spec["method"],
                    description=spec["description"],
                    parameters=spec["params_schema"],
                )
            )
        else:
            raise ValueError("unsupported tool definition")
    return dict(
        version=message["version"],
        task=message["task"],
        max_calls=message["max_calls"],
        tools=tools,
    )


def encode(protocol, key, name, values):
    if protocol == "jsonrpc":
        return dict(jsonrpc="2.0", id=key, method=name, params=values)
    if protocol == "chat":
        return dict(type="function", id=key, function=dict(name=name, arguments=_json(values)))
    raise ValueError("unsupported office protocol")


def decode(protocol, frame):
    if protocol == "jsonrpc":
        rpc = RPC.model_validate(frame)
        key, name, values = rpc.id, rpc.method, rpc.params
    elif protocol == "chat":
        call = ToolCall.model_validate(frame)
        key, name = call.id, call.function.name
        try:
            values = parse(call.function.arguments)
        except (ValueError, RecursionError) as exc:
            raise ValueError("invalid chat function arguments") from exc
    else:
        raise ValueError("unsupported office protocol")
    if name not in TOOLS or not isinstance(values, dict):
        raise ValueError("expected one known tool and an argument object")
    return key, name, values


class Session:
    def __init__(self, world: Office, protocol):
        self.world = world
        self.protocol = protocol
        self.ids = set()
        self.events = []
        self.delivery = None
        self.pairs = []

    def welcome(self):
        return dict(
            version="atlaseval.office-wire.v1",
            adapter=self.protocol,
            max_calls=MAX_CALLS,
            task=dict(self.world.offer),
            tools=catalog(self.protocol),
        )

    def dispatch(self, frame):
        if self.delivery is not None or len(self.ids) >= MAX_CALLS:
            raise ValueError("session closed or out of calls")
        key, name, values = decode(self.protocol, frame)
        if key in self.ids:
            raise ValueError("reused transport ID")
        if name == "finish":
            self.delivery = Delivery.model_validate(values)
            result = {"code": "received"}
        else:
            result = self.world.call(name, values)
            tag = f"e{len(self.events) + 1}"
            result = dict(ref=tag, **result)
            self.events.append(dict(ref=tag, tool=name, arguments=values, result=result))
        self.ids.add(key)
        if self.protocol == "jsonrpc":
            reply = dict(jsonrpc="2.0", id=key, result=result)
        else:
            reply = dict(role="tool", tool_call_id=key, content=_json(result))
        self.pairs.append((frame, reply))
        return reply


class Client:
    """Offline reference client. No access to service state, scenario or expected labels."""

    def __init__(self, welcome, transport):
        self.task = welcome["task"]
        self.adapter = welcome["adapter"]
        self.transport = transport
        self.seq = 0

    def __call__(self, name, **params):
        self.seq += 1
        key = f"call_{self.seq}"
        # Cross both serialization boundaries even when running in one process.
        msg = parse(_json(encode(self.adapter, key, name, params)))
        reply = parse(_json(self.transport(msg)))
        if self.adapter == "jsonrpc":
            if reply.get("jsonrpc") != "2.0" or reply.get("id") != key or "error" in reply:
                raise ValueError("mismatched RPC result")
            return reply["result"]
        if reply.get("role") != "tool" or reply.get("tool_call_id") != key:
            raise ValueError("mismatched chat tool result")
        return parse(reply["content"])
