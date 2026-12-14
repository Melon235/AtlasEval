"""Exercise the actual SDK, AtlasRuntime executor and Workbench against the private lab."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path

from ..storage import write_json
from .approval import review
from .client import Lab
from .protocol import VERSION, digest, encode


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 3)


async def rejected(lab, profile, stage):
    from atlasos.remote_mcp import RemoteCheckError

    try:
        async with lab.open(profile, count=False):
            return False
    except RemoteCheckError as error:
        return stage in str(error)


async def access_checks(lab):
    results = {}
    with lab.credential(invalid=True):
        results["invalid_token"] = await rejected(lab, lab.profile(), "HTTPS_TLS_INITIALIZE")
    results["untrusted_ca"] = await rejected(lab, lab.profile(ca_file=None), "HTTPS_TLS_INITIALIZE")
    results["private_ip_not_granted"] = await rejected(
        lab, lab.profile(private_ips=[]), "DNS_ADDRESS_POLICY"
    )
    results["changed_schema"] = await rejected(
        lab,
        lab.profile(
            tools=[
                {
                    "name": "ping",
                    "decision": "ALLOW",
                    "side_effecting": False,
                    "schema_sha256": "f" * 64,
                }
            ]
        ),
        "TOOL_SCHEMA",
    )
    events = []
    async with lab.open(events=events) as conn:
        results["ungranted_hidden"] = all(d.name != "mcp_lab_audit" for d in conn.definitions)
        results["wrong_identity"] = (
            await lab.invoke(conn, "ping", {"rid": "wrong_agent"}, actor="other")
        ).is_error
        results["write_suspended"] = (
            await lab.invoke(conn, "write_note", {"rid": "no_review", "note": "fixture"})
        ).is_error
        try:
            await lab.invoke(
                conn, "calculator", {"a": "not an integer", "b": 1, "rid": "invalid_input"}
            )
        except ValueError:
            results["invalid_input"] = True
        else:
            results["invalid_input"] = False
    results["no_denied_dispatch"] = all(e["kind"] != "mcp_dispatch" for e in events)
    return results


async def faults(lab):
    cases = {}
    events = []
    async with lab.open(events=events) as conn:
        result = await lab.invoke(conn, "error_tool", {"rid": "explicit_error"})
        cases["tool_error"] = result.is_error and result.retry_safe is False
        task = asyncio.create_task(lab.invoke(conn, "slow_task", {"rid": "cancel"}))
        try:
            # Observe server admission first, so this is an in-flight cancellation.
            async with asyncio.timeout(3):
                while True:
                    receipt = await lab.audit(secrets.token_hex(16))
                    if any(row["rid"] == "cancel" for row in receipt["body"]["rows"]):
                        break
                    await asyncio.sleep(0.05)
        finally:
            task.cancel()
            (cancelled,) = await asyncio.gather(task, return_exceptions=True)
        cases["cancellation"] = isinstance(cancelled, asyncio.CancelledError) and any(
            e.get("reason") == "CANCELLED_AFTER_DISPATCH" for e in events
        )
    events = []
    async with lab.open(lab.profile(("slow_task",), timeout=1.25), events=events) as conn:
        start = time.monotonic()
        timeout = await lab.invoke(conn, "slow_task", {"rid": "timeout"})
        cases["timeout"] = (
            timeout.is_error
            and timeout.retry_safe is False
            and 1.0 <= time.monotonic() - start < 4
            and any(e["kind"] == "mcp_unknown" for e in events)
        )
    return cases


async def call(lab, conn, name, args):
    start = time.monotonic()
    result = await lab.invoke(conn, name, args)
    ms = elapsed(start)
    return {
        "rid": args["rid"],
        "tool": name,
        "input": digest(args),
        "payload": None if result.is_error else json.loads(result.data),
        "ms": ms,
    }


async def burst(lab, samples, concurrency):
    active = peak = 0

    async def worker(conn, slot):
        nonlocal active, peak
        rows = []
        for index in range(slot, samples, concurrency):
            active += 1
            peak = max(peak, active)
            try:
                rows.append(
                    await call(
                        lab, conn, "calculator", {"rid": f"load_{index:03d}", "a": index, "b": 13}
                    )
                )
            finally:
                active -= 1
        return rows

    async with AsyncExitStack() as stack:
        connections = [
            await stack.enter_async_context(lab.open(lab.profile(("calculator",))))
            for _ in range(concurrency)
        ]
        async with asyncio.TaskGroup() as group:
            batches = [group.create_task(worker(conn, i)) for i, conn in enumerate(connections)]
    return [row for batch in batches for row in batch.result()], peak


async def run_network(lab, root, client, progress):
    stage = progress
    stage("P0")
    start = time.monotonic()
    client["inventory"] = await lab.ready()
    client["init_ms"] = elapsed(start)
    initial = await lab.audit(secrets.token_hex(16))
    if initial["body"]["rows"] or initial["body"]["boot"] != 1:
        raise ValueError("fixture already used, refusing to replay")
    client["initial"] = initial
    if initial["body"]["inventory"] != client["inventory"]:
        raise ValueError("signed fixture inventory mismatch")
    lab.pins = dict(client["inventory"])
    stage("P1")
    async with lab.open() as conn:
        client["calls"] = [
            await call(lab, conn, "ping", {"rid": "probe"}),
            await call(lab, conn, "calculator", {"rid": "sum", "a": 17, "b": 25}),
            await call(lab, conn, "search_docs", {"rid": "doc", "title": "release"}),
        ]
    stage("P2")
    client["access"] = await access_checks(lab)
    decisions = client["reviews"] = []
    for rid in ("approved", "rejected", "drift"):
        decisions.append(await asyncio.to_thread(review, lab, root, rid, "Synthetic note " + rid))
    stage("P3")
    client["faults"] = await faults(lab)
    rows, peak = await burst(lab, client["samples"], client["concurrency"])
    client["peak"] = peak
    client["calls"].extend(rows)
    decisions.append(
        await asyncio.to_thread(review, lab, root, "commit_lost", "Synthetic note commit_lost")
    )
    rebound = await lab.ready(reboot=True)
    client["faults"]["stable_schema"] = rebound == client["inventory"]
    async with lab.open() as conn:
        client["calls"].append(await call(lab, conn, "ping", {"rid": "reconnected"}))


def execute(
    keys: Path,
    out: Path,
    *,
    samples=100,
    concurrency=5,
    deepseek=False,
    simulate_provider=False,
    host_meter=False,
):
    if sum((deepseek, simulate_provider, host_meter)) > 1:
        raise ValueError("MCP provider modes are mutually exclusive")
    if deepseek:
        from .live import require_ready

        require_ready()
    if (
        type(samples) is not int
        or type(concurrency) is not int
        or not (100 <= samples <= 150 and 2 <= concurrency <= 10)
    ):
        raise ValueError("invalid MCP run size")
    from .agent import agents, verified_inputs
    from .report import publish

    target = out.absolute()
    if target.exists() or target.is_symlink():
        raise ValueError("MCP results need a new output directory")
    lab = Lab(keys)
    client = {
        "version": VERSION,
        "session": lab.session,
        "challenge": lab.challenge,
        "samples": samples,
        "concurrency": concurrency,
        "agent": "AtlasRuntime",
    }
    if build_id := os.environ.get("ATLAS_MCP_BUILD_SHA256"):
        client["build_sha256"] = build_id
    phase = "setup"

    def progress(stage):
        nonlocal phase
        phase = stage

    with tempfile.TemporaryDirectory(prefix="atlas-mcp-lab-") as work, lab.credential():
        root = Path(work)
        try:
            asyncio.run(run_network(lab, root, client, progress))
            progress("P4")
            agent, answer = agents(
                lab,
                root,
                deepseek=deepseek,
                simulate_provider=simulate_provider,
                host_meter=host_meter,
            )
            client["agent_evidence"] = agent
            snapshot = asyncio.run(lab.audit(secrets.token_hex(16)))
            client["before_write"] = snapshot
            if answer and verified_inputs(agent, snapshot["body"]):
                client["reviews"].append(review(lab, root, "dag_saved", answer))
            service = asyncio.run(lab.audit(lab.challenge))
            client["peer_match"] = lab.peers == {lab.cfg["address"]}
            client["links"] = lab.links
            progress("P5")
            protected = [lab.token.encode()]
            client["clean"] = not any(
                t in encode([client, service]) for t in protected
            ) and not any(
                lab.token.encode() in p.read_bytes()
                for p in root.rglob("*")
                if p.is_file() and not p.is_symlink()
            )
            if not client["clean"]:
                raise ValueError("protected material detected, refusing to export")
            return publish(target, client, service, key=lab.key)
        except Exception as error:
            # Never print raw tool inputs, exception groups or downstream credentials.
            diagnostic = {
                "version": VERSION,
                "passed": False,
                "phase": phase,
                "error": type(error).__name__,
            }
            if not target.exists():
                target.mkdir(mode=0o700, parents=True)
                write_json(target / "failure.json", diagnostic)
            raise ValueError(f"MCP {phase} incomplete ({type(error).__name__})") from None
