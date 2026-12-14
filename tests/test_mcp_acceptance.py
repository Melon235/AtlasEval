"""Independent, local acceptance evidence. No AtlasRuntime or Docker is needed here."""

import json
from copy import deepcopy

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from atlaseval.cli import app
from atlaseval.mcp_bench.protocol import GRANTS, VERSION, digest, encode, read
from atlaseval.mcp_bench.report import LABELS, publish, verify
from atlaseval.mcp_bench.score import ACCESS
from atlaseval.mcp_bench.service import Journal


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    return build_reference(tmp_path_factory, "a" * 32)


def build_reference(tmp_path_factory, session):
    """Build one minimal signed run with the real fixture journal and a separate client."""
    signer = Ed25519PrivateKey.generate()
    key = signer.public_key().public_bytes_raw().hex()
    root = tmp_path_factory.mktemp("mcp-journal")
    log = Journal(root, session)
    inventory = {tool: digest(tool) for tool in GRANTS}
    calls = []
    reviews = []

    def snapshot(marker):
        log.count("tools/call")
        log.count("audits")
        body = log.snapshot(marker * 32)
        body["inventory"] = inventory.copy()
        return {"body": body, "signature": signer.sign(encode(body)).hex()}

    def issue(tool, rid, answer=None, *, outcome="ok", note=None, **fields):
        args = {"rid": rid, **fields}
        if note:
            args["note"] = note
        log.count("tools/call")
        payload = json.loads(log.record(tool, args, answer, outcome=outcome, note=note))
        return {"rid": rid, "tool": tool, "ms": 1, "input": digest(args), "payload": payload}

    def decision(rid, note=None):
        note = note or "Synthetic note " + rid
        send = rid not in ("rejected", "drift")
        acknowledged = send and rid != "commit_lost"
        events = ["mcp_ready", "approval_waiting", "mcp_closed", "approval_decided", "mcp_ready"]
        ledger = []
        output = None
        if send:
            reply = issue("write_note", rid, True, note=note)
            events += ["mcp_dispatch", "mcp_completed" if acknowledged else "mcp_unknown"]
            ledger = ["COMPLETED" if acknowledged else "UNCERTAIN"]
            output = digest(reply["payload"]) if acknowledged else None
        reviews.append(
            dict(
                rid=rid,
                input=digest({"rid": rid, "note": note}),
                note=digest(note),
                reviewed=True,
                prior_dispatches=0,
                safe_projection=True,
                action_digest=digest(rid),
                review_closed=True,
                duplicate_decision_status=200,
                events=events + ["mcp_closed"],
                dispatches=int(send),
                decision="REJECTED" if rid == "rejected" else "APPROVED",
                ledger=ledger,
                output=output,
                terminal="completed" if acknowledged else "failed",
                answer_ok=acknowledged,
            )
        )

    for name in ["initialize", "tools/list", "separate_peer", "terminated"] * 2:
        log.count(name)
    first = snapshot("1")
    calls.extend(
        [
            issue("ping", "probe", 10),
            issue("calculator", "sum", 42, a=17, b=25),
            issue("search_docs", "doc", "Atlas release 7", title="release"),
        ]
    )
    log.count("unauthorized")
    for rid in ("approved", "rejected", "drift"):
        decision(rid)
    issue("error_tool", "explicit_error", outcome="error")
    for rid in ("cancel", "timeout"):
        issue("slow_task", rid, outcome="started")
    log.count("tools/call")
    log.count("audits")
    for i in range(100):
        calls.append(issue("calculator", f"load_{i:03d}", i + 13, a=i, b=13) | {"ms": i + 1})
    decision("commit_lost")
    log = Journal(root, session)
    for event in ("initialize", "terminated", "initialize"):
        log.count(event)
    calls.append(issue("ping", "reconnected", 11))

    inputs = {
        "main": issue("search_docs", "main_read", "Atlas release 7", title="release"),
        "documents": issue("search_docs", "dag_doc", "Atlas release 7", title="release"),
        "numbers": issue("calculator", "dag_calc", 42, a=18, b=24),
    }
    checkpoint = snapshot("2")
    replies = {k: v["payload"] for k, v in inputs.items()}
    merged = {"document": replies["documents"], "calculation": replies["numbers"]}
    decision("dag_saved", encode(merged).decode())
    final = snapshot("3")
    refs = [
        {"block_id": k, "identity": digest(k)}
        for k in ("task:combine", "task-output:documents", "task-output:numbers")
    ]
    events = ["mcp_ready", "mcp_dispatch", "mcp_completed", "mcp_closed"]
    nodes = {
        k: dict(tool_names=[v["tool"]], inputs=[v["input"]], events=list(events), released=True)
        for k, v in inputs.items()
    }
    nodes["combine"] = dict(events=[])
    agent = dict(
        mode="scripted",
        model="scripted-mcp",
        nodes=nodes,
        replies=replies,
        merged=deepcopy(merged),
        status="succeeded",
        planner_attempts=1,
        plan_digest=digest("plan"),
        node_status=dict.fromkeys(["combine", "documents", "numbers"], "completed"),
        grants={
            "combine": [],
            "documents": ["mcp_lab_search_docs"],
            "numbers": ["mcp_lab_calculator"],
        },
        handoff=dict(
            requested_refs=3,
            resolved_refs=3,
            rendered_refs=3,
            omissions=0,
            references=dict(
                requested_refs=refs,
                resolved_refs=deepcopy(refs),
                rendered_refs=deepcopy(refs[::-1]),
            ),
            protocol="unified_v1",
            view="context-view-v1:" + digest(refs),
        ),
        controls={
            k: dict(
                status="failed",
                producer=e,
                consumer="BLOCKED_DEPENDENCY",
                consumer_requests=0,
                dispatches=0,
            )
            for k, e in (("missing", "CONTEXT_INVALID"), ("wrong_grant", "MCP_TOOL_FAILED"))
        },
    )
    client = dict(
        version=VERSION,
        session=session,
        challenge="3" * 32,
        agent="test-runtime",
        initial=first,
        before_write=checkpoint,
        inventory=inventory,
        links=dict(attempted=14, closed=14, connected=14),
        samples=100,
        concurrency=5,
        peak=5,
        init_ms=2,
        peer_match=True,
        calls=calls,
        reviews=reviews,
        clean=True,
        agent_evidence=agent,
        access=dict.fromkeys(ACCESS, True),
        faults=dict(tool_error=True, cancellation=True, timeout=True, stable_schema=True),
    )
    return client, final, key


@pytest.fixture
def trial(reference):
    return deepcopy(reference)


def test_offline_replay_is_exact(tmp_path, trial):
    client, service, key = trial
    output = tmp_path / "snapshot"
    result = publish(output, client, service, key=key)
    assert result["passed"] and not result["live_verified"]
    assert result["metrics"]["latency"] == {"p50_ms": 50, "p95_ms": 95, "p99_ms": 99}
    assert result["metrics"]["business_calls"] == 113 and result["metrics"]["unknown_actions"] == 1
    assert set(LABELS) == {
        test for group in read(output / "summary.json")["checks"].values() for test in group
    }
    assert verify(output, key=key, expected=result["seal_sha256"]) == result
    runner = CliRunner()
    args = ["mcp", "verify", str(output), "--key", key, "--expected-sha256", result["seal_sha256"]]
    actual = runner.invoke(app, args)
    assert actual.exit_code == 0 and json.loads(actual.stdout) == result
    assert runner.invoke(app, [*args, "--require-live"]).exit_code == 1
    assert runner.invoke(app, [*args[:3], "--require-live"]).exit_code == 2
    with pytest.raises(ValueError, match="new output"):
        publish(output, client, service, key=key)
    duplicate = tmp_path / "again"
    replay = runner.invoke(
        app,
        [
            "mcp",
            "score",
            str(output / "client.json"),
            str(output / "service.json"),
            "--key",
            key,
            "--out",
            str(duplicate),
        ],
    )
    assert replay.exit_code == 0 and json.loads(replay.stdout) == result
    assert {p.name: p.read_bytes() for p in duplicate.iterdir()} == {
        p.name: p.read_bytes() for p in output.iterdir()
    }


@pytest.mark.parametrize(
    "name",
    [
        "client.json",
        "service.json",
        "report.html",
        "summary.json",
        "seal.json",
        "extra",
        "symlink",
        "missing",
        "key",
        "digest",
    ],
)
def test_reject_changed_seal_or_file(tmp_path, trial, name):
    client, service, key = trial
    output = tmp_path / "report"
    expected = publish(output, client, service, key=key)["seal_sha256"]
    if name == "key":
        key = "e" * 64
    elif name == "digest":
        expected = "f" * 64
    elif name == "symlink":
        html = output / "report.html"
        html.rename(tmp_path / "external.html")
        html.symlink_to(tmp_path / "external.html")
    elif name == "missing":
        (output / "summary.json").rename(tmp_path / "moved")
    else:
        with (output / name).open("ab") as f:
            f.write(b" ")
    with pytest.raises(ValueError):
        verify(output, key=key, expected=expected)


@pytest.mark.parametrize(
    "phase,path,value",
    [
        ("P0", "inventory.ping", "0" * 64),
        ("P0", "links.closed", 1),
        ("P0", "peer_match", False),
        ("P1", "calls.1.payload.answer", 0),
        ("P2", "reviews.0.prior_dispatches", 1),
        ("P2", "reviews.1.decision", "APPROVED"),
        ("P2", "reviews.2.dispatches", 1),
        (
            "P2",
            "reviews.0.events",
            ["approval_waiting", "mcp_dispatch", "approval_decided", "mcp_completed"],
        ),
        ("P2", "access.invalid_token", False),
        ("P2", "clean", False),
        ("P3", "reviews.3.ledger", ["COMPLETED"]),
        ("P3", "faults.cancellation", False),
        ("P3", "faults.stable_schema", False),
        ("P3", "peak", 1),
        ("P4", "agent_evidence.grants.combine", ["mcp_lab_search_docs"]),
        ("P4", "agent_evidence.handoff.references.rendered_refs.1.identity", "0" * 64),
        (
            "P4",
            "agent_evidence.handoff.references.resolved_refs.0.block_id",
            "task-output:documents",
        ),
        ("P4", "agent_evidence.handoff.omissions", 1),
        ("P4", "agent_evidence.controls.missing.dispatches", 1),
        ("P4", "agent_evidence.nodes.main.events", []),
        ("P4", "agent_evidence.merged.calculation.answer", 0),
        ("P4", "agent_evidence.mode", "deepseek"),
        ("P5", "calls.7.payload.answer", 1000),
    ],
)
def test_scores_fail_independently_of_the_seal(tmp_path, trial, phase, path, value):
    client, service, key = trial
    target = client
    *parts, last = path.split(".")
    for part in parts:
        target = target[int(part) if part.isdigit() else part]
    target[last] = value
    result = publish(tmp_path / "failing", client, service, key=key)
    assert not result["passed"] and not result["phases"][phase]
    assert result["failed_checks"] and not result["live_verified"]


@pytest.mark.parametrize(
    "name",
    [
        "signer",
        "signature",
        "receipt",
        "stale",
        "duplicate",
        "latency",
        "initial",
        "before_write",
        "extra_signature",
        "sample_count",
    ],
)
def test_reject_unsigned_or_ambiguous_data(trial, name):
    from atlaseval.mcp_bench.score import grade

    client, service, key = trial
    if name == "signer":
        key = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
    elif name == "signature":
        service["signature"] = "0" * 128
    elif name == "receipt":
        service["body"]["notes"].pop("commit_lost")
    elif name == "stale":
        client["challenge"] = client["initial"]["body"]["challenge"]
    elif name == "duplicate":
        client["calls"].append(client["calls"][0])
    elif name == "latency":
        client["calls"][9]["ms"] = float("nan")
    elif name == "extra_signature":
        service["other"] = "value"
    elif name == "sample_count":
        client["samples"] = True
    else:
        client[name]["body"]["challenge"] = "4" * 32
    with pytest.raises(ValueError):
        grade(client, service, key=key)


def test_model_attribution_needs_specific_sources_and_usage(trial):
    from atlaseval.mcp_bench.score import grade

    client, service, key = trial
    agent = client["agent_evidence"]
    agent.update(
        model="deepseek-flash",
        mode="simulated",
        provider=dict(
            source="offline",
            thinking="enabled",
            reasoning_effort="high",
            reported=8,
            requests=8,
            reasoning_observed=8,
            settled=True,
            tokens=768,
            cost_cny=0,
            roles={"main": 2, "planner": 1, "documents": 2, "numbers": 2, "combine": 1},
        ),
    )

    def score():
        return grade(client, service, key=key)

    assert score()["passed"] and not score()["live_verified"]
    agent["mode"] = "deepseek"
    assert not score()["passed"]
    provider = agent["provider"]
    provider.update(source="openai", cost_cny=0.005)
    assert score()["live_verified"]
    for key_name, value in {
        "reasoning_effort": "low",
        "reasoning_observed": 0,
        "settled": False,
        "reported": 7,
        "requests": 22,
        "cost_cny": 6,
        "roles": {},
        "tokens": 100001,
    }.items():
        previous = provider[key_name]
        provider[key_name] = value
        assert not score()["live_verified"]
        provider[key_name] = previous


def test_journal_uses_durable_single_commit(tmp_path):
    store = Journal(tmp_path, "one")
    args = {"rid": "test", "note": "sample"}
    store.record("write_note", args, True, note="sample")
    restarted = Journal(tmp_path, "one")
    with pytest.raises(ValueError, match="duplicate"):
        restarted.record("write_note", args, True, note="sample")
    snapshot = restarted.snapshot("read")
    assert snapshot["notes"] == {"test": digest("sample")}
    assert [(r["outcome"], r["committed"]) for r in snapshot["rows"]] == [
        ("ok", 1),
        ("duplicate", 0),
    ]
    with pytest.raises(ValueError, match="fresh"):
        Journal(tmp_path, "different")


def test_batch_rechecks_each_seal_and_pools_samples(tmp_path, trial, tmp_path_factory):
    import shutil

    from atlaseval.mcp_bench.aggregate import aggregate

    build = {"concurrency": 5, "samples": 100, "trials": 2, "mode": "scripted"}
    (tmp_path / "build.json").write_bytes(encode(build))
    second = build_reference(tmp_path_factory, "b" * 32)
    for i, (client, service, key) in enumerate((trial, second), 1):
        out = tmp_path / f"run-{i:02d}"
        client["build_sha256"] = digest(build)
        if i == 2:
            for call in client["calls"]:
                call["ms"] += 100
        result = publish(out / "acceptance", client, service, key=key)
        (out / "result.json").write_bytes(encode(result))
        (out / "identity.json").write_bytes(
            encode({"version": VERSION, "session": client["session"], "public_key": key})
        )
    result = aggregate(tmp_path)
    assert result["passed"] and result["timed_calls"] == result["correct"] == 200
    assert result["latency"] == {"p50_ms": 100, "p95_ms": 190, "p99_ms": 198}
    assert result["unknown_actions"] == 2 and result["committed"] == 6
    expected = result["aggregate_sha256"]
    (tmp_path / "aggregate.json").write_bytes(encode(result))
    command = CliRunner().invoke(
        app, ["mcp", "aggregate", str(tmp_path), "--expected-sha256", expected]
    )
    assert command.exit_code == 0 and json.loads(command.stdout) == result
    with pytest.raises(ValueError, match="digest"):
        aggregate(tmp_path, expected="0" * 64)
    (tmp_path / "aggregate.json").write_bytes(encode(result | {"correct": 1}))
    with pytest.raises(ValueError, match="digest"):
        aggregate(tmp_path)
    (tmp_path / "aggregate.json").write_bytes(encode(result))
    (tmp_path / "build.json").write_bytes(encode(build | {"mode": "deepseek"}))
    with pytest.raises(ValueError, match="build"):
        aggregate(tmp_path)
    (tmp_path / "build.json").write_bytes(encode(build))
    (tmp_path / "run-02").rename(tmp_path / "archived")
    with pytest.raises(ValueError, match="coverage"):
        aggregate(tmp_path)
    shutil.copytree(tmp_path / "run-01", tmp_path / "run-02")
    with pytest.raises(ValueError, match="reused"):
        aggregate(tmp_path)
