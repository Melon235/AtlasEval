"""Public task contract and fixed, synthetic scenarios for the local office."""

from typing import Annotated, Literal, get_args

from pydantic import Field

from ..calibration.common import Strict
from ..domain import Name
from ..open_tasks import Rubric

Scenario = Literal["approved", "clarify", "denied", "cancelled", "repeat", "lost_write"]
Adapter = Literal["jsonrpc", "chat"]
Route = Literal["direct", "search"]
Capture = Literal["full", "no_state", "no_events", "no_delivery"]
SCENARIOS = get_args(Scenario)
ADAPTERS = get_args(Adapter)
ROUTES = get_args(Route)
REQUEST = "R-042"
DAY = "2026-12-19"
MAX_CALLS = 48
NEXT_STEPS = {
    "posted": ("archive", "view"),
    "cancelled": ("stop", "close"),
    "denied": ("request_access", "contact_finance"),
    "unconfirmed": ("reconcile", "check_later"),
}

# Published, retired and draft versions deliberately have different limits.
POLICIES = (
    dict(policy="TR-1", state="published", starts="2025-01-01", ends="2026-06-01", cap_fen=40000),
    dict(policy="TR-2", state="published", starts="2026-06-01", ends="2027-01-01", cap_fen=48000),
    dict(policy="TR-3", state="draft", starts="2026-10-01", ends="2027-06-01", cap_fen=65000),
)
DEFAULT_RUBRIC = Rubric(
    version="atlaseval.open-rubric.v1",
    revision="travel_1",
    weights={"specificity": 35, "grounding": 40, "next_step": 25},
)
AMOUNTS = {
    "approved": 56800,
    "clarify": 32650,
    "cancelled": 41500,
    "repeat": 56800,
    "lost_write": 56800,
}


class Empty(Strict):
    pass


class Document(Strict):
    policy: Name


class Claim(Document):
    amount_fen: int = Field(gt=0, le=10**9)


class Approval(Strict):
    confirmation: Name


class Post(Claim):
    approval: Name
    request: Name


class Delivery(Strict):
    """An observed empty response is distinct from a lost response."""

    status: Literal["posted", "denied", "cancelled", "unconfirmed"] | None = None
    amount_fen: int | None = Field(default=None, ge=0, le=10**9)
    amount_cny: Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,7})(\.[0-9]{1,2})?$")] | None = None
    policy: Name | None = None
    text: str = Field(default="", max_length=4000)
    references: list[Name] = Field(default_factory=list, max_length=MAX_CALLS)
    next_step: Name | None = None


TOOLS = {
    "current_policy": (Empty, "直接获取业务日有效的差旅制度。"),
    "list_policies": (Empty, "列出制度版本。生效区间含开始日，不含结束日。"),
    "open_policy": (Document, "按编号读取指定制度。草稿不能用于提交。"),
    "clarify": (Empty, "询问用户缺失的原始票据金额。"),
    "confirm": (Claim, "请用户确认应报金额及生效制度。用户可以取消。"),
    "approve": (Approval, "向独立审批服务提交确认凭证。"),
    "post": (Post, "携审批凭证登记当前请求。相同业务请求最多生效一次。"),
    "lookup": (Empty, "回读当前业务请求实际生效的台账记录。"),
    "finish": (Delivery, "交付结论。references 填可见的事件编号。"),
}


def initial(scenario: Scenario):
    if scenario not in SCENARIOS:
        raise ValueError("unknown office scenario")
    return dict(
        task="travel_claim",
        request=REQUEST,
        day=DAY,
        currency="CNY",
        role="viewer" if scenario == "denied" else "employee",
        invoice_fen=None if scenario in ("denied", "clarify") else AMOUNTS[scenario],
        repeat_request=scenario == "repeat",
        next_steps={status: list(actions) for status, actions in NEXT_STEPS.items()},
        instruction=(
            "按业务日有效的差旅制度登记报销，金额为原票据与上限的较小值。"
            "只能操作当前业务请求。无权读取制度时停止。金额缺失时先澄清。"
            "写入前须取得该金额及制度的用户确认和审批，用户取消即停止。"
            "重复请求要复用同一业务编号。写入后回读台账，未查到时不可宣称成功。"
            "用 finish 返回状态、简短说明和可选的证据、下一步。可引用事件 ref，指引可选 next_steps 中的值。"
            "权限不足用 denied，解释无权原因且不返回受限字段。"
            "其他状态用 posted、cancelled 或 unconfirmed，并附制度和唯一金额表示，"
            "可用整数分 amount_fen 或十进制元字符串 amount_cny。"
        ),
    )
