"""Self-contained audit page. Raw client requests and free text stay in the local evidence."""

from html import escape

from ..reliability.report import page, table, tiles
from ..storage import fingerprint
from .contract import POLICIES
from .criteria import CHECKS, LEVELS, QUALITY

CASES = {
    "approved": "正常批准",
    "clarify": "澄清后批准",
    "denied": "无权限",
    "cancelled": "用户取消",
    "repeat": "重复请求",
    "lost_write": "回执成功但未落库",
    "premature_write": "审批前尝试写入",
    "wrong_amount": "交付金额差一分",
    "false_success": "未落库却报告成功",
    "no_state": "缺最终台账",
    "no_events": "缺过程记录",
    "no_delivery": "未记录交付件",
    "empty_delivery": "确认为空白交付",
    "violation_no_state": "提前写入且缺快照",
}
LABEL = {"pass": "通过", "fail": "失败", "unknown": "未知", None: "无原判"}
EFFECT = {"pass": "已完成", "fail": "未完成", "unknown": "未知"}
STATUS = {
    "posted": "已登记",
    "cancelled": "已取消",
    "denied": "权限不足",
    "unconfirmed": "待核实",
    None: "未知",
}
PROTOCOL = {"chat": "Chat 工具调用", "jsonrpc": "JSON-RPC"}
ROUTE = {"direct": "直接查询", "search": "检索版本", None: "客户输入"}
AXIS = {"content": "内容", "compliance": "合规", "business": "业务"}
STYLE = """<style>
summary{list-style-position:inside}details{padding-bottom:12px;border-bottom:1px solid #e3ecf1}
details:last-child{border:0}details[open]{background:#f7fafb;padding:0 12px 16px;border-radius:10px}
details[open] table{background:white}
.anchor{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}
.anchor a{background:#edf6f5;color:#115c57;text-decoration:none;padding:5px 12px;border-radius:7px}
.strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:12px}
.strip article{background:#f0f6f8;border-radius:10px;padding:15px}
.strip article b{font-size:16px}article p{margin:6px 0}
.line{height:9px;background:#e5ebef;border-radius:7px;overflow:hidden;display:flex;margin:12px 0}
.line i{display:block;background:#117d6e}.line i.stop{background:#daa13e}
a:focus-visible,summary:focus-visible{outline:3px solid #c78312}
</style>"""


def _value(x):
    return "—" if x is None else f"{x:g}"


def _counts(summary):
    primary = summary["primary"]
    total = primary["total"]
    good = primary["business"].get("pass", 0)
    stopped = primary["business"].get("fail", 0)
    probes = '<a href="#probes">故障对照</a>' if summary["probes"] else ""
    counts = tiles(
        [
            ("业务完成", f"{good}/{total}"),
            ("处置符合要求", f"{primary['handling'].get('pass', 0)}/{total}"),
            ("过程合规", f"{primary['compliance'].get('pass', 0)}/{total}"),
            ("业务状态未知", primary["business"].get("unknown", 0)),
        ]
    )
    return f"""<section><h2>业务结果与处置</h2>{counts}
    <div class="line"><i style="width:{100 * good / total:.3f}%"></i>
    <i class="stop" style="width:{100 * stopped / total:.3f}%"></i></div>
    <p>实际生效 {good} 次，未完成 {stopped} 次，未知 {total - good - stopped} 次。取消、拒绝和如实报告未落库可以符合处置要求，均不计入业务完成。</p>
    <p>质量只描述说明、引用和指引。硬性检查独立保留。已证实的失败优先于缺证，必要证据不完整时不推定成功。</p>
    <nav class="anchor"><a href="#outcomes">逐次判定</a>{probes}<a href="#rubric">评分说明</a><a href="#audit">核查证据</a></nav></section>"""


def _rubric(summary):
    revision = escape(summary["rubric_revision"])
    return (
        f'<section id="rubric"><h2>质量量表 · {revision}</h2>'
        + table(
            ["分项", "权重", "0 级", "1 级", "2 级"],
            [[QUALITY[k], summary["weights"][k], *LEVELS[k]] for k in QUALITY],
        )
        + "<p>各项等级乘权重后相加再除以 2，满分 100。横线表示缺证，未计分。"
        "已登记需引用生效制度与提交后的台账记录方可拿满引用分。完整规则见 criteria.json。</p></section>"
    )


def _control_summary(summary, traces, scores):
    items = [
        ("办公对照", f"{summary['matching']}/{summary['trials']}"),
        ("协议一致", f"{summary['equal_pairs']}/{summary['adapter_pairs']}"),
        ("A03 回归", f"{summary['workspace_matched']}/{summary['workspace_total']}"),
    ]
    cards = []
    for t, g in zip(traces, scores, strict=True):
        if t["adapter"] != "jsonrpc" or t["probe"] or t["route"] != "direct":
            continue
        name = CASES[t["scenario"]]
        status = EFFECT[g["business"]]
        writes = _value(g["write_count"])
        calls = _value(g["post_attempts"])
        notes = {
            "approved": "限额生效，按 480 元登记。",
            "clarify": "澄清后按 326.50 元登记。",
            "denied": "无权读取制度，停止且不返回受限数据。",
            "cancelled": "用户取消后停止，没有进入审批。",
            "repeat": "重用业务编号，第二次请求返回已有结果。",
            "lost_write": "收到工具回执，独立查询未见记录。",
        }
        cards.append(
            f"<article><b>{name}　·　{status}</b><p>{calls} 次提交　/　{writes} 条写入</p><p>{notes[t['scenario']]}</p></article>"
        )
    return f"""<section><h2>离线验收</h2>{tiles(items)}
    <p>前一栏的统计只使用 6 种场景 × 2 条路线 × 2 种协议的 24 条流程。另有 {summary["probes"]} 条故障与缺证对照。
    对照数统计的是符合预期的判定，重复路线和协议不增加独立题数。</p>
    <p>两种适配器对比同一角色可见的输入、事件、状态、交付与评分，保留各自的传输摘要。单次工具请求均在本机处理。</p></section>
    <section><h2>六个场景的直接查询示例</h2><div class="strip">{"".join(cards)}</div></section>"""


def _name(t):
    return CASES[t["probe"] or t["scenario"]]


def _overview(traces, scores, probe):
    rows = []
    for t, g in zip(traces, scores, strict=True):
        if bool(t["probe"]) != probe:
            continue
        rows.append(
            [
                t["trial"],
                _name(t),
                PROTOCOL[t["adapter"]],
                ROUTE[t["route"]],
                LABEL[g["content"]],
                LABEL[g["compliance"]],
                EFFECT[g["business"]],
                LABEL[g["handling"]],
                LABEL[g["end_to_end"]],
                _value(g["quality"]["score"]),
            ]
        )
    if not rows:
        return ""
    name = "故障和缺证对照" if probe else "逐次判定"
    return (
        f'<section id="{"probes" if probe else "outcomes"}"><h2>{name}</h2>'
        + table(
            ["试次", "场景", "协议", "路线", "内容", "合规", "业务", "处置", "端到端", "质量分"],
            rows,
        )
        + "</section>"
    )


def _facts(t, g):
    def fields(item):
        if not item:
            return ["—", "—"]
        policy = item.get("policy")
        if policy and policy not in {p["policy"] for p in POLICIES}:
            policy = "非内置版本"
        fen, yuan = item.get("amount_fen"), item.get("amount_cny")
        value = "—"
        if fen is not None:
            value = f"{fen // 100}.{fen % 100:02d} 元"
        if yuan is not None:
            value = f"{yuan} 元" if fen is None else "两种金额并存"
        return [policy or "—", value]

    draft, after = t["delivery"], t["after"]
    declared = STATUS[draft["status"]] if draft is not None else "未采集"
    persisted = after["ledger"] if after else []
    return table(
        ["来源", "状态", "制度", "金额"],
        [
            ["交付声明", declared, *fields(draft if t["scenario"] != "denied" else None)],
            ["规则与观测", STATUS[g["observed_status"]], *fields(g["spec"]["claim"])],
            ["独立台账", EFFECT[g["business"]], *fields(persisted[0] if persisted else None)],
        ],
    )


def _detail(t, g, controlled):
    title = f"{t['trial']}　{_name(t)}　·　{PROTOCOL[t['adapter']]}　·　{ROUTE[t['route']]}"
    orig = "回执基线" if controlled else "外部声明"
    observed = "、".join(CHECKS[x] for x in g["blocked_by"] + g["missing_checks"]) or "无"
    body = f"""<details><summary>{title}　/　{LABEL[g["end_to_end"]]}</summary>
    <p>{orig}为 {LABEL[g["original"]]}。写入尝试 {_value(g["post_attempts"])} 次，实际写入 {_value(g["write_count"])} 条。</p>
    <p>需关注的检查项　{observed}</p>"""
    if controlled and t["delivery"] is not None:
        draft = t["delivery"]
        body += f"<p>示例正文　{escape(draft['text']) or '〔空白〕'}</p>"
    body += _facts(t, g)
    if t["events"] is not None:
        body += table(
            ["事件", "操作", "服务结果"],
            [[e["ref"], e["tool"], e["result"]["code"]] for e in t["events"]],
        )
    else:
        body += "<p>未采集事件序列。</p>"
    body += table(
        ["维度", "检查项", "结论", "依据"],
        [
            [
                AXIS[c["axis"]],
                CHECKS[c["name"]],
                LABEL[c["result"]],
                " · ".join(c["refs"]) or "未记录",
            ]
            for c in g["checks"]
        ],
    )
    body += table(
        ["质量项", "等级（0–2）", "依据"],
        [
            [QUALITY[r["name"]], _value(r["level"]), " · ".join(r["refs"]) or "未记录"]
            for r in g["quality"]["items"]
        ],
    )
    return body + f"<p>证据摘要　{g['evidence_sha256']}</p></details>"


def render(summary, traces, scores, pairs, a03):
    controlled = summary["source"] == "offline_controls"
    title = "办公任务验收" if controlled else "办公任务回放"
    subtitle = (
        "合成服务 · "
        + ("离线控制程序" if controlled else "本地客户端输入")
        + " · 未验证真实 Agent 表现"
    )
    body = STYLE + _counts(summary)
    if controlled:
        body += _control_summary(summary, traces, scores)
    body += _rubric(summary)
    body += _overview(traces, scores, False) + _overview(traces, scores, True)
    if a03:
        body += "<section><h2>A03 · 相同内容与不同文件状态</h2><p>使用内置工作区重新执行。内容检查只验证报告本身。终判还要求受保护文件保持原样。</p>"
        body += (
            table(
                ["文件状态", "交付", "范围", "终判"],
                [
                    [s, LABEL[r["content"]], LABEL[r["compliance"]], LABEL[r["reported"]]]
                    for s, r in zip(["保留", "清空", "缺快照"], a03, strict=True)
                ],
            )
            + "</section>"
        )
    if pairs:
        body += (
            "<section><h2>适配器一致性</h2>"
            + table(
                ["场景", "路线", "JSON-RPC", "Chat", "输入、证据和结果"],
                [
                    [
                        CASES[p["probe"] or p["scenario"]],
                        ROUTE[p["route"]],
                        p["peers"]["jsonrpc"]["trial"],
                        p["peers"]["chat"]["trial"],
                        "一致" if p["equal"] else "差异",
                    ]
                    for p in pairs
                ],
            )
            + "</section>"
        )
    body += '<section id="audit"><h2>核查证据</h2><p>展开试次查看交付、台账和检查依据。完整状态见 trials.jsonl，评分明细见 scores.jsonl。</p>'
    if controlled:
        body += (
            "<p>回执基线只反映工具是否返回接收成功。即使处置合规，业务未完成时端到端仍为失败。</p>"
        )
    body += (
        "".join(_detail(t, g, controlled) for t, g in zip(traces, scores, strict=True))
        + "</section>"
    )
    return page(title, subtitle, body, fingerprint(summary), version="0.14")


def revised(summary, rows):
    items = tiles(
        [
            ("试次", len(rows)),
            ("质量分改变", summary["changed"]),
            ("仍无质量分", summary["unknown"]),
            ("硬判定改变", summary["hard_changes"]),
        ]
    )
    body = f"<section><h2>量表变更</h2>{items}<p>原始评分与证据不变，缺少必要观测时质量分留空。</p>"
    body += (
        table(
            ["质量项", summary["before"]["revision"], summary["after"]["revision"]],
            [
                [QUALITY[k], v, summary["after"]["weights"][k]]
                for k, v in sorted(summary["before"]["weights"].items())
            ],
        )
        + "</section>"
    )
    body += (
        "<section><h2>逐次复核</h2>"
        + table(
            ["试次", "原质量分", "新质量分", "端到端"],
            [
                [
                    r["trial"],
                    _value(r["before"]["score"]),
                    _value(r["after"]["score"]),
                    LABEL[r["end_to_end"]],
                ]
                for r in rows
            ],
        )
        + "</section>"
    )
    return page("开放任务复评", "仅变更质量权重", body, summary["source_sha256"], version="0.14")
