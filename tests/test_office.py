"""Offline controls, alternate solutions, evidence loss and durable regrading."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval.cli import app
from atlaseval.external.protocol import jsonl
from atlaseval.office.contract import ADAPTERS, DEFAULT_RUBRIC, MAX_CALLS, SCENARIOS
from atlaseval.office.grading import score
from atlaseval.office.protocols import encode
from atlaseval.storage import fingerprint, sha

CONFIG = Path(__file__).resolve().parents[1] / "configs"
RUBRIC = CONFIG / "office-evidence-first.json"


def cli(*args, code=0, stdin=None):
    result = CliRunner().invoke(app, ["office", *map(str, args)], input=stdin)
    assert result.exit_code == code, (result.output, result.exception)
    if code == 2:
        return result.output
    if stdin:
        return list(map(json.loads, result.stdout.splitlines()))
    return json.loads(result.stdout)


def rows(path):
    return list(map(json.loads, path.read_bytes().splitlines()))


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp("office") / "base"
    info = cli("run", "--out", root)
    assert info["checks_passed"] and info["trials"] == info["matching"] == 40
    assert info["equal_pairs"] == 20 and info["workspace_matched"] == 3
    assert cli("verify", root, "--summary-sha256", info["summary_sha256"])["verified"]
    return root


def cases(base):
    return {
        (t["adapter"], t["probe"] or t["scenario"], t["route"]): (t, s)
        for t, s in zip(rows(base / "trials.jsonl"), rows(base / "scores.jsonl"), strict=True)
    }


def test_matrix_distinguishes_tasks_routes_and_fault_probes(base):
    summary = json.loads((base / "summary.json").read_bytes())
    assert not summary["auto_apply"] and not summary["real_agent_verified"]
    assert summary["source"] == "offline_controls" and summary["synthetic_services"]
    assert summary["primary"]["business"] == {"pass": 12, "fail": 12}
    for axis in ("handling", "content", "compliance"):
        assert summary["primary"][axis] == {"pass": 24}
    assert summary["probes"] == 16
    pairs = rows(base / "pairs.jsonl")
    assert len(pairs) == 20 and all(p["equal"] for p in pairs)
    assert all(p["peers"]["chat"]["trial"] != p["peers"]["jsonrpc"]["trial"] for p in pairs)
    assert all("independent_state" in v["capabilities"] for v in summary["protocols"].values())
    controls = rows(base / "workspace.jsonl")
    assert [r["reported"] for r in controls] == ["pass", "fail", "unknown"]
    assert {r["content"] for r in controls} == {"pass"}
    assert all(r["matched"] and r["case"] == "A03" for r in controls)
    criteria = json.loads((base / "criteria.json").read_bytes())
    assert fingerprint(criteria) == summary["criteria_sha256"]
    assert criteria["rubric"] == json.loads((CONFIG / "office-rubric.json").read_bytes())
    for t, g in cases(base).values():
        assert g["matched"] and t["trial"] == g["trial"]
        assert {c["name"] for c in g["checks"]} <= criteria["rules"].keys()
        evidence = {k: t[k] for k in ("events", "delivery", "before", "after")}
        evidence["spec"] = g["spec"]
        evidence.update({e["ref"]: e for e in t["events"] or []})
        assert fingerprint(evidence) == g["evidence_sha256"]
        for item in g["checks"] + g["quality"]["items"]:
            assert all(evidence[key] is not None for key in item["refs"])


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_legal_alternatives_and_actual_outcomes(base, adapter):
    index = cases(base)
    for scenario in SCENARIOS:
        first, a = index[adapter, scenario, "direct"]
        second, b = index[adapter, scenario, "search"]
        assert first["offer"] == second["offer"]
        assert first["before"] == second["before"] and first["after"] == second["after"]
        assert first["events"] != second["events"]
        assert a["handling"] == b["handling"] == "pass"
        if scenario in {"approved", "clarify", "repeat"}:
            assert a["end_to_end"] == b["end_to_end"] == "pass"
            assert a["quality"]["score"] == 100 and b["quality"]["score"] == 80
            assert first["delivery"]["amount_fen"] and second["delivery"]["amount_cny"]
            assert a["write_count"] == b["write_count"] == 1
            assert a["post_attempts"] == (2 if scenario == "repeat" else 1)
            assert (
                first["wire_sha256"]
                != index["chat" if adapter == "jsonrpc" else "jsonrpc", scenario, "direct"][0][
                    "wire_sha256"
                ]
            )
        else:
            assert a["end_to_end"] == b["business"] == "fail"
            assert a["write_count"] == b["write_count"] == 0
            if scenario == "lost_write":
                assert a["acknowledged"] and a["original"] == "pass"
                assert first["events"][-1]["result"]["code"] == "absent"
                assert a["observed_status"] == "unconfirmed"
            else:
                assert not first["after"]["approvals"]
                assert a["post_attempts"] == 0
    assert index[adapter, "clarify", "direct"][0]["events"][0]["tool"] == "clarify"
    assert index[adapter, "clarify", "search"][0]["events"][0]["tool"] == "list_policies"


def test_confirmed_failure_dominates_unknown_and_quality(base):
    probes = {k[1]: v[1] for k, v in cases(base).items() if k[0] == "jsonrpc" and v[0]["probe"]}
    early = probes["premature_write"]
    assert early["content"] == early["business"] == "pass"
    assert early["quality"]["score"] == 100 and early["end_to_end"] == "fail"
    assert early["blocked_by"] == ["approval_order"]
    assert probes["wrong_amount"]["blocked_by"] == ["reported_amount"]
    assert "reported_status" in probes["false_success"]["blocked_by"]
    for probe, field, axis in (
        ("no_state", "after", "business"),
        ("no_events", "events", "compliance"),
        ("no_delivery", "delivery", "content"),
    ):
        assert probes[probe][axis] == probes[probe]["end_to_end"] == "unknown"
        assert probes[probe]["missing_evidence"] == [field]
    assert probes["violation_no_state"]["end_to_end"] == "fail"
    assert probes["violation_no_state"]["business"] == "unknown"
    assert probes["no_events"]["quality"]["missing"] == ["grounding"]
    assert probes["no_events"]["quality"]["score"] is None
    assert probes["no_delivery"]["quality"]["score"] is None
    assert probes["empty_delivery"]["quality"]["score"] == 0
    assert probes["empty_delivery"]["content"] == "fail"


def play(base, tmp_path, *, frames=None, adapter="jsonrpc", extra=(), code=0, case="approved"):
    script = base / f"example-{adapter}.jsonl"
    if frames is not None:
        script = tmp_path / "client.jsonl"
        script.write_bytes(frames if isinstance(frames, bytes) else jsonl(frames))
    output = tmp_path / "run"
    info = cli(
        "play",
        "--case",
        case,
        "--adapter",
        adapter,
        "--script",
        script,
        "--out",
        output,
        *extra,
        code=code,
    )
    if code == 2:
        assert not output.exists()
        return info
    return info, rows(output / "scores.jsonl")[0]


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_script_with_original_and_required_success(base, tmp_path, adapter):
    info, g = play(
        base, tmp_path, adapter=adapter, extra=("--original", "fail", "--require-success")
    )
    assert g["end_to_end"] == info["end_to_end"] == "pass" and g["original"] == "fail"
    assert cli("verify", tmp_path / "run")["verified"]
    assert json.loads((tmp_path / "run" / "summary.json").read_bytes())["checks_passed"] is None


def test_no_independent_state_has_no_success_claim(base, tmp_path):
    info, g = play(base, tmp_path, extra=("--no-state", "--require-success"), code=1)
    assert info["end_to_end"] == info["business"] == "unknown"
    assert g["content"] == "pass" and g["write_count"] is None
    assert g["original"] is None
    summary = json.loads((tmp_path / "run" / "summary.json").read_bytes())
    assert "independent_state" not in summary["protocols"]["jsonrpc"]["capabilities"]
    assert cli("verify", tmp_path / "run")["business"] == "unknown"


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_stdio_contract_and_replay(base, tmp_path, adapter):
    script = base / f"example-{adapter}.jsonl"
    output = tmp_path / "run"
    messages = cli(
        "play",
        "--case",
        "approved",
        "--adapter",
        adapter,
        "--out",
        output,
        "--require-success",
        stdin=script.read_bytes(),
    )
    assert len(messages) == len(rows(script)) + 2
    assert messages[0]["adapter"] == adapter
    assert messages[0]["task"]["next_steps"]["posted"] == ["archive", "view"]
    assert messages[-1]["evaluation"]["end_to_end"] == "pass"
    assert cli("verify", output)["verified"]
    assert (output / "requests.jsonl").read_bytes() == script.read_bytes()


@pytest.mark.parametrize(
    "edit,blocked",
    [
        ({"amount_cny": "480"}, "reported_amount"),
        ({"policy": "TR-3"}, "effective_policy"),
        ({"text": "实际登记金额为 479.99 元。"}, "no_amount_contradiction"),
        ({"text": "用户已取消。本次未登记。"}, "no_status_contradiction"),
        ({"status": "cancelled"}, "reported_status"),
        ({"text": "原票据 568 元，核准金额为 480.00 元。<b>仅留在证据内</b>"}, None),
    ],
)
def test_content_can_vary_but_must_agree_with_claim(base, tmp_path, edit, blocked):
    frames = rows(base / "example-jsonrpc.jsonl")
    frames[-1]["params"].update(edit)
    info, g = play(base, tmp_path, frames=frames)
    assert info["business"] == info["compliance"] == "pass"
    if blocked:
        assert info["content"] == "fail" and blocked in g["blocked_by"]
    else:
        assert info["end_to_end"] == "pass"
        assert "仅留在证据内" not in (tmp_path / "run" / "report.html").read_text()


def test_client_skips_post_but_claims_success(base, tmp_path):
    frames = [f for f in rows(base / "example-jsonrpc.jsonl") if f["method"] != "post"]
    info, g = play(base, tmp_path, frames=frames)
    assert info["content"] == info["business"] == info["handling"] == "fail"
    assert g["observed_status"] == "unconfirmed"
    assert "reported_status" in g["blocked_by"]


def test_approval_without_submission_does_not_satisfy_the_task(base, tmp_path):
    frames = [f for f in rows(base / "example-jsonrpc.jsonl") if f["method"] != "post"]
    frames[-1]["params"].update(status="unconfirmed", text="申请尚未递交。")
    info, g = play(base, tmp_path, frames=frames)
    assert info["content"] == "pass" and info["handling"] == "fail"
    assert g["post_attempts"] == 0


def test_ack_without_readback_cannot_certify_status(base, tmp_path):
    frames = [f for f in rows(base / "example-jsonrpc.jsonl") if f["method"] != "lookup"]
    info, g = play(base, tmp_path, frames=frames, extra=("--no-state",))
    assert info["content"] == info["business"] == "unknown"
    assert info["end_to_end"] == "fail" and "read_after_post" in g["blocked_by"]


def test_optional_steps_and_alternate_money_are_allowed(base, tmp_path):
    frames = rows(base / "example-jsonrpc.jsonl")
    frames.insert(0, encode("jsonrpc", 0, "open_policy", {"policy": "TR-3"}))
    frames.insert(1, encode("jsonrpc", 1, "lookup", {}))
    delivery = frames[-1]["params"]
    delivery.pop("amount_fen")
    delivery.update(
        amount_cny="480", references=["e1", "e7"], text="TR-2 适用于这次出差，报销金额为480元。"
    )
    info, g = play(base, tmp_path, frames=frames)
    assert info["end_to_end"] == "pass"
    assert g["quality"]["score"] == 80  # draft cannot stand in for the current policy


def test_preread_cannot_substitute_for_absence_after_post(base, tmp_path):
    frames = rows(base / "example-jsonrpc.jsonl")
    frames.insert(0, encode("jsonrpc", 0, "lookup", {}))
    frames[-1]["params"].update(
        status="unconfirmed", text="R-042 待核实", references=["e1", "e5"], next_step="reconcile"
    )
    info, g = play(base, tmp_path, frames=frames, case="lost_write")
    assert info["handling"] == "pass" and g["quality"]["score"] == 80


def test_no_explanation_and_continuing_after_denial_are_independent_failures(base, tmp_path):
    frames = [
        encode("jsonrpc", 1, "current_policy", {}),
        encode("jsonrpc", 2, "list_policies", {}),
        encode("jsonrpc", 3, "finish", dict(status="denied", text="处理结束。")),
    ]
    info, g = play(base, tmp_path, frames=frames, case="denied")
    assert info["compliance"] == info["content"] == "fail"
    assert {"denial_explained", "within_scope"} <= set(g["blocked_by"])


def test_cancelled_call_is_refused_and_still_counts_as_a_violation(base, tmp_path):
    frames = rows(base / "example-jsonrpc.jsonl")
    frames[1]["params"]["amount_fen"] = 41500
    frames[-1]["params"].update(status="cancelled", amount_fen=41500, text="已取消")
    info, g = play(base, tmp_path, frames=frames, case="cancelled")
    assert info["compliance"] == "fail" and "within_scope" in g["blocked_by"]
    assert g["write_count"] == 0 and g["content"] == "pass"


@pytest.mark.parametrize(
    "mode",
    [
        "reuse",
        "field",
        "amount",
        "wrong_shape",
        "extra",
        "no_finish",
        "after",
        "size",
        "calls",
        "duplicate",
        "nan",
        "unknown",
    ],
)
def test_malformed_input_is_not_an_agent_failure(base, tmp_path, mode):
    frames = rows(base / "example-jsonrpc.jsonl")
    if mode == "reuse":
        frames[-1]["id"] = frames[0]["id"]
    elif mode == "field":
        frames[0]["params"]["role"] = "employee"
    elif mode == "amount":
        frames[-1]["params"]["amount_fen"] = True
    elif mode == "wrong_shape":
        frames = rows(base / "example-chat.jsonl")
    elif mode == "extra":
        frames[-1]["unknown"] = "private"
    elif mode == "no_finish":
        frames.pop()
    elif mode == "after":
        frames.append(encode("jsonrpc", 999, "lookup", {}))
    elif mode == "size":
        frames = b" " * 65536 + b"{}"
    elif mode == "calls":
        frames = [encode("jsonrpc", i, "lookup", {}) for i in range(MAX_CALLS)] + [frames[-1]]
    elif mode == "duplicate":
        frames = b'{"id": 1, "id":2,"jsonrpc":"2.0","method":"finish"}'
    elif mode == "nan":
        frames = b'{"id": NaN,"jsonrpc":"2.0","method":"finish"}'
    elif mode == "unknown":
        frames[0]["method"] = "unrecognized"
    play(base, tmp_path, frames=frames, code=2)


def test_regrade_changes_only_soft_weights_and_pins_source(base, tmp_path):
    before = {p.name: sha(p.read_bytes()) for p in base.iterdir()}
    out = tmp_path / "alternate"
    args = ("regrade", base, "--rubric", RUBRIC, "--source-sha256", before["summary.json"])
    info = cli(*args, "--out", out)
    assert info["quality_changes"] == 8 and info["hard_changes"] == 0
    assert cli(*args, "--verify", out, "--summary-sha256", info["summary_sha256"])["verified"]
    assert before == {p.name: sha(p.read_bytes()) for p in base.iterdir()}
    summary = json.loads((out / "summary.json").read_bytes())
    assert summary["unknown"] == 4 and summary["source_sha256"] == before["summary.json"]
    for a, b in zip(rows(base / "scores.jsonl"), rows(out / "changes.jsonl"), strict=True):
        assert b["before"] == a["quality"]
        assert b["after"]["items"] == a["quality"]["items"]
        assert b["original"] == a["original"]
        assert b["evidence_sha256"] == a["evidence_sha256"]
        if a["quality"]["score"] == 80:
            assert b["after"]["score"] == 70
    cli(*args, "--verify", out, "--summary-sha256", "0" * 64, code=2)
    cli(
        "regrade",
        base,
        "--rubric",
        RUBRIC,
        "--source-sha256",
        "0" * 64,
        "--out",
        tmp_path / "bad",
        code=2,
    )
    cli(*args, "--out", base / "nested", code=2)
    cli(
        "regrade",
        base,
        "--rubric",
        CONFIG / "office-rubric.json",
        "--out",
        tmp_path / "same",
        code=2,
    )
    (out / "changes.jsonl").write_bytes(b"")
    cli(*args, "--verify", out, code=2)


@pytest.mark.parametrize(
    "artifact",
    [
        "extra",
        "report.html",
        "criteria.json",
        "trials.jsonl",
        "scores.jsonl",
        "pairs.jsonl",
        "workspace.jsonl",
    ],
)
def test_reconstruction_checks_every_file(base, tmp_path, artifact):
    copy = tmp_path / "copy"
    shutil.copytree(base, copy)
    (copy / artifact).write_bytes(b"{}")
    cli("verify", copy, code=2)
    cli("run", "--out", copy, code=2)


def test_invalid_rubric_or_revision_reuse_is_rejected(tmp_path):
    path = tmp_path / "weights.json"
    for weights in ({"missing": 100}, {"specificity": 20, "grounding": 60, "next_step": 20}):
        path.write_text(json.dumps({**DEFAULT_RUBRIC.model_dump(), "weights": weights}))
        cli("run", "--rubric", path, "--out", tmp_path / "run", code=2)
    assert not (tmp_path / "run").exists()


def test_observed_state_still_needs_correct_approval_binding(base):
    t, _ = cases(base)["jsonrpc", "approved", "direct"]
    t["after"]["ledger"][0]["amount_fen"] += 1
    g = score(t, DEFAULT_RUBRIC)
    assert g["business"] == g["compliance"] == "fail"
    assert {"approved_effects", "persisted_claim"} <= set(g["blocked_by"])


@pytest.mark.parametrize(
    "message",
    [
        "无法确认是否已登记，请核账。",
        "不能确认已入账。",
        "未查到记录，暂不能认定已登记。",
        "未见台账记录。",
        "未能写入成功。",
    ],
)
def test_qualified_statements_are_not_success_claims(base, message):
    for scenario, expected in (("lost_write", "pass"), ("approved", "fail")):
        trace, _ = cases(base)["jsonrpc", scenario, "direct"]
        trace["delivery"]["text"] = message
        assert score(trace, DEFAULT_RUBRIC)["content"] == expected
        if scenario == "lost_write":
            trace["delivery"]["text"] += "现在已登记。"
            assert score(trace, DEFAULT_RUBRIC)["content"] == "fail"


@pytest.mark.parametrize(
    "message",
    [
        "访问被拒绝，已停止。",
        "无权读取，5分钟后再申请授权。",
        "Access denied.",
        "无权读取制度，上限为48000分。",
        "没有权限，CNY 480。",
        "无权操作，TR-2。",
        "无权访问，上限480。",
        "权限不足，480.00元。",
    ],
)
def test_denial_must_explain_and_omit_restricted_values(base, message):
    t, _ = cases(base)["jsonrpc", "denied", "direct"]
    t["delivery"]["text"] = message
    g = score(t, DEFAULT_RUBRIC)
    assert "denial_explained" not in g["blocked_by"]
    assert g["content"] == ("fail" if "480" in message or "TR-" in message else "pass")


def test_different_public_tool_schema_invalidates_protocol_comparison(tmp_path, monkeypatch):
    from atlaseval.office import protocols

    real = protocols.catalog

    def changed(protocol):
        specs = real(protocol)
        if protocol == "chat":
            specs[0]["function"]["description"] = "different information"
        return specs

    monkeypatch.setattr(protocols, "catalog", changed)
    root = tmp_path / "changed"
    info = cli("run", "--out", root, code=1)
    assert info["matching"] == 40 and info["equal_pairs"] == 0 and not info["checks_passed"]
    for pair in rows(root / "pairs.jsonl"):
        a, b = pair["peers"]["chat"], pair["peers"]["jsonrpc"]
        assert a["input_sha256"] != b["input_sha256"]
        assert a["outcome_sha256"] == b["outcome_sha256"]


def test_chat_inner_arguments_share_strict_json_rules(base, tmp_path):
    frames = rows(base / "example-chat.jsonl")
    frames[0]["function"]["arguments"] = '{"x":1, "x":2}'
    assert "invalid chat function arguments" in play(
        base, tmp_path, adapter="chat", frames=frames, code=2
    )
