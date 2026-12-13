"""Static reports from allowlisted values, with no scripts or remote resources."""

from html import escape

TITLES = {
    "swe-bench": "SWE-bench",
    "terminal-bench": "Terminal-Bench 2.0",
    "tau2-bench": "τ²-Bench",
}
BLOCKS = {
    "incomplete": "有未判分试次",
    "different_conditions": "环境、判分或模拟用户设置不同",
    "same_receipt": "重复使用同一份结果",
}
STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f1f5f8;color:#19364a;font:15px/1.6 system-ui,sans-serif}
main{max-width:1080px;margin:auto;padding:32px 22px}header,section{border-radius:16px;margin-bottom:18px;padding:24px}
header{background:#123148;color:#fff}small{font-weight:700;letter-spacing:.12em;color:#9be1d3}
h1{font-size:32px;line-height:1.2;margin:14px 0}h2{font-size:18px;margin:0 0 12px}
p{margin:7px 0;overflow-wrap:anywhere}header p{color:#d8e8ef}strong{color:#fff5dc}
section{background:#fff;border:1px solid #dce5eb}section p{font-size:14px;color:#476375}
.scroll{overflow:auto}table{font-size:14px;width:100%;border-collapse:collapse;text-align:left;white-space:nowrap;font-variant-numeric:tabular-nums}
th,td{padding:10px 12px;border-bottom:1px solid #e7eef2}th{background:#edf6f6;color:#146e69}
td:first-child{font-weight:650}tr:hover{background:#f5fafb}footer{color:#4a6475;font-size:12px;overflow-wrap:anywhere}
@media(max-width:580px){main{padding:14px 10px}section,header{padding:16px}h1{font-size:27px}}
"""


def pct(x):
    return "—" if x is None else f"{x:.2%}"


def render(report: dict, rows: list[dict]):
    scope, agents = report["scope"], report["agents"]
    title = TITLES.get(scope["suite"], scope["suite"])
    origin = "合成验收样例" if scope["fixture"] else "外部结果导入"
    subtitle = " · ".join(
        str(x)
        for x in (
            scope["revision"],
            scope["domain"],
            scope["split"],
            f"{report['tasks']} 题",
            f"每题 {scope['samples']} 次",
            f"{len(agents)} 组",
        )
        if x
    )
    notice = "按上游格式导入，未独立复判或提交官方榜单。"
    campaign = report.get("campaign")
    if campaign:
        gateway = campaign["gateway"] or {}
        origin = "合成验收样例" if scope["fixture"] else "AtlasEval 调度"
        if gateway.get("provider") == "offline":
            origin += " · 离线模拟模型"
        notice = (
            "仅验证接入流程，不能推断模型能力。"
            if scope["fixture"] or gateway.get("provider") == "offline"
            else "由原生验证器判分，未提交官方榜单。"
        )
        subtitle += " · " + campaign["lane"]
    html = [
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · AtlasEval</title>
<style>{STYLE}</style><main><header><small>ATLASEVAL　 /　 BENCHMARKS</small>
<h1>{title}</h1><p>{escape(subtitle)}</p><strong>{origin}　·　{notice}</strong></header>"""
    ]
    md = [f"# {title} · AtlasEval", subtitle, f"**{origin}**　{notice}"]

    def table(heading, caption, headers, items):
        def tr(values, tag="td"):
            return "<tr>" + "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values) + "</tr>"

        html.append(
            f"<section><h2>{escape(heading)}</h2><p>{escape(caption)}</p>"
            '<div class="scroll"><table><thead>'
            + tr(headers, "th")
            + "</thead><tbody>"
            + "".join(tr(r) for r in items)
            + "</tbody></table></div></section>"
        )
        lines = [headers, ["---"] * len(headers), *items]
        md.extend(
            [
                "## " + heading,
                caption,
                "\n".join("| " + " | ".join(map(str, row)) + " |" for row in lines),
            ]
        )

    table(
        "成绩与覆盖率",
        f"指标为 {report['metric']}。仅完整记录显示可比较成绩。已判均值只描述收到有效奖励的试次。",
        ["Agent", "已收 / 计划", "有效判分", "已判均值", "可比较成绩"],
        [
            [
                k,
                f"{v['received']} / {v['expected']}",
                v["scored"],
                pct(v["observed_mean"]),
                pct(v["score"]),
            ]
            for k, v in agents.items()
        ],
    )
    if campaign:
        meta = {a["name"]: a for a in campaign["agents"]}
        condition = f"时限 {campaign['timeout_seconds']} 秒。"
        if gateway:
            thought = gateway.get("thinking") or "未指定"
            if gateway["provider"] == "offline":
                condition += "使用离线响应。"
            else:
                condition += f"模型 {campaign['model']}。"
            thinking = {"enabled": "开启", "disabled": "关闭"}.get(thought, "未指定")
            condition += f"思考模式{thinking}。"
            if gateway.get("run_cost"):
                condition += f"本轮费用上限 {gateway['run_cost']} {gateway['currency']}。"
        if scope["suite"] == "tau2-bench":
            condition += "模拟用户及辅助判分单独计量。"

        def cost(v):
            values = [v["usage"][k]["estimated_cost"] for k in ("agent", "simulator")]
            return "—" if None in values else f"{sum(values):.6f}"

        table(
            "执行条件与用量",
            condition,
            ["Agent", "运行方式", "请求", "Token", "模拟端请求", "模拟端 Token", "总估算费用"],
            [
                [
                    label,
                    meta[label]["mode"] if meta[label]["kind"] == "atlas" else meta[label]["kind"],
                    v["usage"]["agent"]["requests"],
                    v["usage"]["agent"]["tokens"],
                    v["usage"]["simulator"]["requests"],
                    v["usage"]["simulator"]["tokens"],
                    cost(v),
                ]
                for label, v in agents.items()
            ],
        )
    if scope["suite"] == "swe-bench":
        table(
            "解决率",
            "只有全组收到有效判分后才显示解决率。待判补丁保存在 predictions 目录。"
            if campaign
            else "沿用上游固定分母。空补丁、错误和未提交项均不计为已解决。环境故障单列。",
            ["Agent", "已解决", "空补丁", "环境故障", "解决率"],
            [
                [
                    k,
                    v["reasons"].get("resolved", 0),
                    v["reasons"].get("empty_patch", 0),
                    v["reasons"].get("infra_failure", 0),
                    pct(v["resolved_fraction"]),
                ]
                for k, v in agents.items()
            ],
        )
    if scope["suite"] == "tau2-bench":
        table(
            "多次成功率",
            "pass^k 表示无放回选 k 次均获满分的概率，逐题计算再取平均。部分奖励只进入平均分。",
            ["Agent", *[f"pass^{k}" for k in range(1, scope["samples"] + 1)]],
            [
                [
                    k,
                    *[
                        pct(v.get("pass_hat_k", {}).get(str(i)))
                        for i in range(1, scope["samples"] + 1)
                    ],
                ]
                for k, v in agents.items()
            ],
        )
    if report["comparisons"]:
        table(
            "同题对照",
            "各题先取试次均值。差值为右组减左组，仅描述本次结果。请另行核对模型、工具和预算条件。",
            ["左组", "右组", "右组胜 / 平 / 负", "差值或暂停原因"],
            [
                [
                    c["left"],
                    c["right"],
                    "—" if c["blocked"] else f"{c['right_wins']} / {c['ties']} / {c['left_wins']}",
                    BLOCKS[c["blocked"]] if c["blocked"] else f"{c['delta'] * 100:+.2f} 个百分点",
                ]
                for c in report["comparisons"]
            ],
        )
    table(
        "逐次记录",
        "结果文件摘要截取前 12 位。完整 SHA-256 见 trials.jsonl。缺失值不按零分处理。",
        ["编号", "Agent", "题目", "序号", "判分", "结果", "证据摘要"],
        [
            [
                r["id"],
                r["agent"],
                r["task"],
                r["index"] + 1,
                pct(r["reward"]),
                r["reason"],
                (r["evidence"] or "—")[:12],
            ]
            for r in rows
        ],
    )
    footer = f"任务匹配依据 {report['binding']} · Manifest SHA-256 {report['manifest_sha256']}"
    html.append(f"<footer>{escape(footer)}</footer></main></html>")
    md.append(footer)
    return {"report.html": "\n".join(html).encode(), "report.md": ("\n\n".join(md) + "\n").encode()}
