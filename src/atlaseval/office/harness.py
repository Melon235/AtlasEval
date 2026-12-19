"""Run a deterministic matrix or consume a client's line-delimited tool calls."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from ..calibration.common import Label, Strict
from ..external.protocol import jsonl, parse
from ..storage import fingerprint
from .contract import MAX_CALLS, Adapter, Scenario
from .controls import exercise, matrix
from .protocols import Client, Session, normalize_welcome
from .world import Office


class ClientSpec(Strict):
    scenario: Scenario
    adapter: Adapter
    capture: Literal["full", "no_state"]
    original: Label | None


def _event_trace(session, welcome, before, *, name, capture, route=None, probe=None, original=None):
    if session.delivery is None:
        raise ValueError("the last request must be finish")
    scenario = session.world.scenario
    # An adapter without authoritative state never silently acquires that capability.
    after = None if capture == "no_state" else session.world.snapshot()
    events = None if capture == "no_events" else session.events
    delivery = None if capture == "no_delivery" else session.delivery.model_dump()
    if route and events is not None:
        # A deliberately limited receipt-only baseline used for comparison.
        original = "pass" if any(e["result"]["code"] == "accepted" for e in events) else "unknown"
    return dict(
        trial=name,
        scenario=scenario,
        adapter=session.protocol,
        route=route,
        probe=probe,
        capture=capture,
        original=original,
        original_source=("ack_control" if route else "declared") if original else None,
        offer=welcome["task"],
        input_sha256=fingerprint(normalize_welcome(welcome)),
        before=before,
        events=events,
        after=after,
        delivery=delivery,
        wire_sha256=fingerprint([welcome, session.pairs]),
    )


def controls():
    traces = []
    examples = {}
    checks = {}
    with TemporaryDirectory(prefix="atlas-office-") as folder:
        for i, (adapter, scenario, route, probe, fault, capture, expected) in enumerate(matrix()):
            name = f"O{i + 1:03d}"
            world = Office(Path(folder) / f"{name}.db", scenario)
            before = world.snapshot()
            s = Session(world, adapter)
            welcome = s.welcome()
            exercise(Client(welcome, s.dispatch), route, fault)
            trace = _event_trace(
                s, welcome, before, name=name, capture=capture, route=route, probe=probe
            )
            traces.append(trace)
            checks[name] = expected
            if (
                scenario == "approved"
                and not probe
                and (
                    (adapter == "chat" and route == "search")
                    or (adapter == "jsonrpc" and route == "direct")
                )
            ):
                examples[f"example-{adapter}.jsonl"] = jsonl(request for request, _ in s.pairs)
    return traces, checks, examples


def _frames(lines):
    for index, line in enumerate(lines):
        if index >= MAX_CALLS or len(line) > 65536:
            raise ValueError("too many calls or oversized command")
        try:
            yield parse(line)
        except (ValueError, RecursionError) as exc:
            raise ValueError("invalid JSON line in tool stream") from exc


def client(spec, lines, *, send=None):
    with TemporaryDirectory(prefix="atlas-office-") as folder:
        world = Office(Path(folder) / "office.db", spec.scenario)
        before = world.snapshot()
        s = Session(world, spec.adapter)
        welcome = s.welcome()
        if send:
            send(welcome)
        for frame in _frames(lines):
            reply = s.dispatch(frame)
            if send:
                send(reply)
                if s.delivery is not None:
                    break
        trace = _event_trace(
            s, welcome, before, name="T001", capture=spec.capture, original=spec.original
        )
        frames = jsonl(request for request, _ in s.pairs)
        if any(len(line) > 65536 for line in frames.splitlines()):
            raise ValueError("canonical request exceeds replay limit")
        return [trace], {}, {"requests.jsonl": frames}


def send_line(message):
    print(json.dumps(message, ensure_ascii=False, separators=(",", ":")), flush=True)
