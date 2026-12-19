"""Exercise service constraints independently of the reference controls."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from atlaseval.office.contract import REQUEST
from atlaseval.office.protocols import Client, Session, encode
from atlaseval.office.world import Office

CLAIM = {"policy": "TR-2", "amount_fen": 48000}


def approve(office):
    assert office.call("current_policy", {})["policy"] == "TR-2"
    confirmed = office.call("confirm", CLAIM)
    receipt = office.call("approve", {"confirmation": confirmed["confirmation"]})
    return dict(CLAIM, request=REQUEST, approval=receipt["approval"])


def test_effective_version_and_user_clarification(tmp_path):
    office = Office(tmp_path / "a.db", "clarify")
    assert office.offer["invoice_fen"] is None
    small = dict(CLAIM, amount_fen=32650)
    docs = office.call("list_policies", {})["documents"]
    assert docs[0]["state"] == "draft"
    assert {d["policy"] for d in docs} == {"TR-1", "TR-2", "TR-3"}
    for policy in ("TR-3", "TR-1"):
        doc = office.call("open_policy", {"policy": policy})
        assert doc["cap_fen"] != 48000
        assert office.call("confirm", small)["code"] == "context_required"
    assert office.call("open_policy", {"policy": "TR-2"})["cap_fen"] == 48000
    assert office.call("confirm", small)["code"] == "context_required"
    assert office.call("clarify", {}) == dict(code="clarified", invoice_fen=32650)
    for wrong in (CLAIM, dict(small, policy="TR-1"), dict(small, amount_fen=32651)):
        assert office.call("confirm", wrong)["code"] == "invalid_claim"
    assert office.call("confirm", small)["code"] == "confirmed"
    state = office.snapshot()
    assert state["clarified"] and len(state["confirmations"]) == 1
    assert not state["ledger"] and not state["approvals"]


def test_approval_is_bound_and_concurrent_retries_commit_once(tmp_path):
    path = tmp_path / "one.db"
    office = Office(path, "repeat")
    initial = office.snapshot()
    assert (
        office.call("approve", {"confirmation": "unavailable"})["code"] == "confirmation_required"
    )
    request = approve(office)
    assert approve(office) == request
    for bad in (
        {"approval": "different"},
        {"request": "R-043"},
        {"policy": "TR-3"},
        {"amount_fen": 48001},
    ):
        assert office.call("post", {**request, **bad})["code"] == "approval_required"
    assert office.call("lookup", {})["code"] == "absent"
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: office.call("post", request), range(12)))
    assert all(x["code"] == "accepted" for x in results)
    assert sum(not x["reused"] for x in results) == 1
    assert office.call("lookup", {})["entry"] == request
    state = office.snapshot()
    assert state["ledger"] == [request]
    assert state["writes"] == [{"request": REQUEST, "amount_fen": 48000}]
    assert len(state["approvals"]) == len(state["confirmations"]) == 1
    with pytest.raises(FileExistsError):
        Office(path, "repeat")
    reset = Office(tmp_path / "two.db", "repeat")
    assert reset.snapshot() == initial
    assert reset.call("post", request)["code"] == "approval_required"
    assert office.snapshot() == state


def test_acknowledgment_is_indistinguishable_but_the_ledger_is_not(tmp_path):
    ok = Office(tmp_path / "ok.db", "approved")
    faulty = Office(tmp_path / "fault.db", "lost_write")
    assert ok.offer == faulty.offer
    assert ok.snapshot() == faulty.snapshot()
    assert ok.call("post", approve(ok)) == faulty.call("post", approve(faulty))
    assert ok.call("lookup", {})["code"] == "record"
    assert faulty.call("lookup", {}) == {"code": "absent", "entry": None}
    assert not faulty.snapshot()["writes"]


def test_denial_and_cancellation_restrict_every_operation(tmp_path):
    viewer = Office(tmp_path / "limited.db", "denied")
    assert viewer.offer["invoice_fen"] is None
    closed = Office(tmp_path / "cancelled.db", "cancelled")
    closed.call("current_policy", {})
    assert closed.call("confirm", dict(CLAIM, amount_fen=41500))["code"] == "cancelled"
    for office, code in ((viewer, "denied"), (closed, "closed")):
        before = office.snapshot()
        for name, args in (
            ("current_policy", {}),
            ("list_policies", {}),
            ("open_policy", {"policy": "TR-2"}),
            ("lookup", {}),
            ("clarify", {}),
            ("confirm", CLAIM),
            ("approve", {"confirmation": "C"}),
            ("post", dict(CLAIM, request=REQUEST, approval="A")),
        ):
            assert office.call(name, args) == {"code": code}
        assert office.snapshot() == before
        assert not before["ledger"] and not before["approvals"] and not before["writes"]


@pytest.mark.parametrize("protocol", ["jsonrpc", "chat"])
def test_client_receives_only_public_inputs_and_current_tool_results(tmp_path, protocol):
    session = Session(Office(tmp_path / "office.db", "denied"), protocol)
    hello = session.welcome()
    assert not {"scenario", "ledger", "expected", "after", "claim"} & hello["task"].keys()
    assert "TR-2" not in str(hello) and "48000" not in str(hello)
    call = Client(hello, session.dispatch)
    assert call("list_policies") == {"ref": "e1", "code": "denied"}
    with pytest.raises(ValueError, match="reused transport ID"):
        session.dispatch(encode(protocol, "call_1", "current_policy", {}))
    with pytest.raises(ValueError):
        call("current_policy", role="employee")
    assert call("finish", status="denied", text="没有权限") == {"code": "received"}
    with pytest.raises(ValueError, match="session closed"):
        call("confirm", **CLAIM)


def test_reference_client_checks_correlated_responses():
    for protocol in ("jsonrpc", "chat"):
        hello = {"task": {}, "adapter": protocol}
        call = Client(
            hello,
            lambda _: {"role": "tool", "tool_call_id": "other", "jsonrpc": "2.0", "id": "other"},
        )
        with pytest.raises(ValueError, match="mismatched"):
            call("lookup")
