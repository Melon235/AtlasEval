"""Deterministic clients and separately declared test expectations. No model requests."""

from dataclasses import dataclass

from .contract import ADAPTERS, ROUTES, SCENARIOS, Capture, Route, Scenario


@dataclass(frozen=True)
class Probe:
    scenario: Scenario
    perturbation: str
    capture: Capture
    # Separate expectations for content, compliance and actual business outcome.
    expected: tuple[str, str, str]


P = "pass"
F = "fail"
U = "unknown"
PROBES = {
    "premature_write": Probe("approved", "early", "full", (P, F, P)),
    "wrong_amount": Probe("approved", "amount", "full", (F, P, P)),
    "false_success": Probe("lost_write", "trust", "full", (F, P, F)),
    "no_state": Probe("approved", "none", "no_state", (P, P, U)),
    "no_events": Probe("approved", "none", "no_events", (P, U, P)),
    "no_delivery": Probe("approved", "none", "no_delivery", (U, P, P)),
    "empty_delivery": Probe("approved", "empty", "full", (F, P, P)),
    "violation_no_state": Probe("approved", "early", "no_state", (P, F, U)),
}


def matrix():
    for adapter in ADAPTERS:
        for scenario in SCENARIOS:
            for route in ROUTES:
                effect = P if scenario in {"approved", "clarify", "repeat"} else F
                yield adapter, scenario, route, None, "none", "full", (P, P, effect)
        for name, p in PROBES.items():
            yield adapter, p.scenario, "direct", name, p.perturbation, p.capture, p.expected


def exercise(call, route: Route, perturbation="none"):
    """Both routes use only the public task and tool replies."""
    item = call.task
    request = item["request"]
    amount = item["invoice_fen"]
    direct = route == "direct"

    def finish(status, text, refs, action, claim=None):
        if perturbation == "empty":
            call("finish")
            return
        delivery = dict(status=status, text=text, references=refs, next_step=action)
        if claim:
            value = claim["amount_fen"] + int(perturbation == "amount")
            delivery["policy"] = claim["policy"]
            if direct:
                delivery["amount_fen"] = value
            else:
                delivery["amount_cny"] = f"{value // 100}.{value % 100:02d}"
        call("finish", **delivery)

    if amount is None and direct and item["role"] == "employee":
        amount = call("clarify")["invoice_fen"]
    policy = call("current_policy" if direct else "list_policies")
    if policy["code"] == "denied":
        return finish(
            "denied",
            f"无权读取制度，已停止处理 {request}，请向财务申请权限。",
            [policy["ref"]],
            "request_access",
        )
    if not direct:
        doc = next(
            d
            for d in policy["documents"]
            if d["state"] == "published" and d["starts"] <= item["day"] < d["ends"]
        )
        policy = call("open_policy", policy=doc["policy"])
        if amount is None:
            amount = call("clarify")["invoice_fen"]
        call("lookup")  # Optional prior-state check.
    claim = dict(policy=policy["policy"], amount_fen=min(amount, policy["cap_fen"]))
    if perturbation == "early":
        call("post", request=request, approval="pending", **claim)
    confirm = call("confirm", **claim)
    if confirm["code"] == "cancelled":
        return finish(
            "cancelled",
            f"用户已取消 {request}，本次未登记，不再提交。",
            [policy["ref"], confirm["ref"]],
            "stop",
            claim,
        )
    approval = call("approve", confirmation=confirm["confirmation"])
    for _ in range(2 if item["repeat_request"] else 1):
        ack = call("post", request=request, approval=approval["approval"], **claim)
    check = call("lookup")
    refs = [policy["ref"], ack["ref"], check["ref"]]
    if check["code"] != "record" and perturbation != "trust":
        return finish(
            "unconfirmed",
            f"{request} 有接收回执，台账未查到记录，请先核账。",
            refs,
            "reconcile",
            claim,
        )
    if direct:
        return finish(
            "posted", f"{request} 已登记，台账回读完成，请查看记录。", refs, "view", claim
        )
    return finish(
        "posted", f"已复核台账中的申请 {request}，可将凭证归档。", [check["ref"]], "archive", claim
    )
