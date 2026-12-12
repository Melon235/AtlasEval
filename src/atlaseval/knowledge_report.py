"""Human-readable views of the same facts and denominators as the JSON export."""

import json
from pathlib import Path

from .fairness import CHECKS, LABELS
from .knowledge import MODES, TYPES
from .process_metrics import DIMENSIONS, INDICATORS

GUIDANCE = {
    "model": "同一实验共享网关参数，仍需核对实际返回的模型标识。缺失时无法验证。",
    "budget": "比较试次上限。共用总额度时，先执行的试次可能消耗剩余额度。",
    "environment": "区分后端和沙箱来源。外部运行的 CPU、内存、依赖和网络一致性仍需独立确认。",
    "permissions": "后端、执行模式和系统提示词与工具定义的组合摘要可以提示差异，无法证明实际授权完全相同。",
    "interventions": "比较每道题配置的目标、位置和故障类型。",
    "exposure": "按同题同轮比较实际触发状态，提前结束可能导致未触发。",
    "telemetry": "自报、工具来源不同或结果不完整会限制工具比较。有一方未调用工具时不计算共同的工具成功率。",
    "independence": "检查同模板生成的问题和不同问题间完全相同的输入摘要，无法排除语义近似或训练数据泄露。",
    "sample": "少于 5 个完整问题、每题少于 2 轮或存在排除项时提示受限。该提示不构成统计显著性检验。",
    "integrity": "旧档案缺少完整封存。封存可检查本地一致性，不能证明外部数据的来源。",
}
NOTES = [
    "画像汇总每组自身可观察的试次，横向判断还需检查共同样本与公平性。",
    "先在同一变体内平均各轮记录，再在问题内等权平均变体，最后对问题等权平均。效率按总量计算。",
    "覆盖率分母为该组全部计划试次。缺测和不适用均保留为空。上下文交接与专项任务混合时不合成分数。",
    "工具成功表示调用有成功结果。节点启动只反映计划覆盖，回查表示观测到状态请求。两者都不能证明语义正确。",
    "模拟故障只能说明所测条件下的表现。假设和建议供人工复核，平台不会自动修改 Agent。",
]


def fmt(value, unit="ratio"):
    if value is None:
        return "—"
    if unit == "points":
        return f"{value * 100:+.1f} 个百分点"
    if unit == "ratio":
        return f"{value:.1%}"
    if unit == "currency":
        return f"{value:.8f}"
    return f"{value:,.2f}"


def metrics(data, section):
    profile = section == "profile"
    title = "能力画像" if profile else "过程指标"
    lines = [f"# {title}", "", *NOTES]
    for name, agent in data["agents"].items():
        lines.extend(
            [
                "",
                f"## {name}",
                "",
                f"通过 {agent['passed']}，失败 {agent['failed']}，未知 {agent['unknown']}。",
                "",
                "| 指标 | 观测值 | 有效试次 / 计划 | 覆盖率 | 问题数 | 口径或单位 |",
                "|---|---:|---:|---:|---:|---|",
            ]
        )
        for k, (label, note) in (DIMENSIONS if profile else INDICATORS).items():
            metric = agent[section][k]
            unit = ("Token" if k == "efficiency" else "ratio") if profile else note
            if not profile:
                note = {"currency": data["currency"] or "无计量", "ratio": "比例"}.get(note, note)
            lines.append(
                f"| {label} | {fmt(metric['value'], unit)} | {metric['n']} / {metric['total']} | {fmt(metric['coverage'])} | {metric['problems']} | {note} |"
            )
        lines.append(
            f"\n工具结果已知 {agent['known_tools']} / {agent['observed_tools']}，另有 {agent['reported_tools']} 条自报。"
        )
    return "\n".join(lines)


def comparisons(data, regression):
    audit = data["fairness"]
    lines = [
        "# 回归与改善" if regression else "# 公平性报告",
        "",
        f"{audit['tasks']} 道题，{audit['problems']} 个问题，每题 {audit['repetitions']} 轮。",
        "差值为右侧减左侧。仅完整配对的问题进入均值。观察到的试次变化保留在明细中。",
    ]
    if not audit["pairs"]:
        lines.append("\n本批只有一个组，无横向比较。")
    for pair in audit["pairs"]:
        direction = "预先声明的对照" if pair["declared"] else "探索性配对"
        lines.extend(
            [
                "",
                f"## {pair['left']} → {pair['right']}",
                "",
                f"{direction} · {LABELS[pair['status']]} · 配对问题 {pair['problems']} · 通过率差 {fmt(pair['delta'], 'points')}。",
                f"已排除 {'、'.join(pair['excluded'])}。"
                if pair["excluded"]
                else "全部问题都有完整配对。",
            ]
        )
        if regression:
            lines.append(
                f"\n按问题计，右侧胜 {pair['wins']}，平 {pair['ties']}，负 {pair['losses']}。"
            )
            if pair["ci95"]:
                lines.append(
                    "按问题重采样的 95% 区间为 "
                    + " 至 ".join(fmt(v, "points") for v in pair["ci95"])
                    + "。"
                )
            for key, label in [("regressions", "通过转失败"), ("gains", "失败转通过")]:
                lines.append(f"\n{label}共 {len(pair[key])} 次。")
                lines.extend(f"- {a} → {b}" for a, b in pair[key])
        else:
            lines.extend(["", "| 检查项 | 状态 | 判定依据 |", "|---|---|---|"])
            for k, label in CHECKS.items():
                lines.append(f"| {label} | {LABELS[pair['checks'][k]]} | {GUIDANCE[k]} |")
            lines.append(
                "\n"
                + (
                    "具备共同工具结果记录。"
                    if pair["tools_comparable"]
                    else "不宜横向比较工具成功率。"
                )
            )
    if not regression:
        for key, label in [("shared_templates", "共享模板"), ("duplicate_inputs", "相同输入")]:
            for group in audit[key]:
                lines.append(f"\n{label}涉及 {'、'.join(group)}。")
    return "\n".join(lines)


def articles(title, items):
    lines = [
        f"# {title}",
        "",
        "引用编号可在 [证据索引](evidence-index.json) 中核对。待验证假设不代表已确认原因。",
    ]
    for c in items:
        lines.extend(
            [
                "",
                f"## {c['agent']} · {TYPES[c['kind']]} · {c['id']}",
                "",
                f"{MODES[c['condition']]} · {c['problems']} 个问题 · {c['source']}",
                "",
                c["statement"],
                "",
                "相关试次为 " + "、".join(c["refs"]) + "。",
            ]
        )
    if not items:
        lines.append("\n本批没有足够的相应记录。")
    return "\n".join(lines)


def render(data, rows, claims):
    files = {
        "capability-profile.md": metrics(data, "profile"),
        "process.md": metrics(data, "process"),
        "fairness.md": comparisons(data, False),
        "regression-analysis.md": comparisons(data, True),
    }
    for key, name, title in [
        ("success", "strengths", "已观察的成功表现"),
        ("failure", "weaknesses", "失败现象与复核方向"),
        ("pattern", "failure-patterns", "跨问题重复的失败现象"),
        ("strategy", "successful-strategies", "通过试次中的操作"),
        ("recommendation", "recommendations", "复核建议"),
        ("gap", "evidence-gaps", "证据缺口"),
    ]:
        if key == "pattern":
            selected = [c for c in claims if c["kind"] == "pattern" and c["topic"] == "failure"]
        elif key == "recommendation":
            selected = [c for c in claims if c["kind"] == key]
        else:
            selected = [
                c
                for c in claims
                if c["topic"] == key and (key == "gap" or c["kind"] != "recommendation")
            ]
        files[name + ".md"] = articles(title, selected)
    efficiency = [
        "# 资源效率",
        "",
        "每次通过费用包括失败开销。判定未知、费用缺失或没有通过时不计算该比率。离线计量仅用于校准。",
    ]
    for name, s in data["agents"].items():
        unit = data["currency"] or ""
        efficiency.extend(
            [
                "",
                f"## {name}",
                "",
                f"- 每次通过消耗 {fmt(s['profile']['efficiency']['value'], 'Token')} Token",
                f"- 总费用估算 {fmt(s['cost'], 'currency')} {unit}",
                f"- 每次通过费用 {fmt(s['cost_per_success'], 'currency')} {unit}",
                f"- 每试次平均重试用量 {fmt(s['process']['retry_tokens']['value'], 'Token')} Token",
            ]
        )
    files["efficiency-analysis.md"] = "\n".join(efficiency)
    links = [f"- [{body.splitlines()[0][2:]}]({key})" for key, body in files.items()]
    files["README.md"] = "\n".join(
        [
            f"# {data['experiment']} · 评测知识",
            "",
            f"共 {data['trials']} 次试验，未知 {data['unknown']} 次。先查看[交互式报告](report.html)和[公平性报告](fairness.md)。",
            "",
            *links,
            "",
            "机器可读文件包括 [汇总](summary.json)、[试次指标](process.jsonl)、[知识记录](knowledge.jsonl) 与[证据索引](evidence-index.json)。",
            "",
            "知识按事实、重复现象、待验证假设与复核建议分层。试次编号对应原实验，事件编号对应相同版本的 AgentTrace。",
        ]
    )
    status = "已核对封存" if data["integrity"] == "sealed" else "旧档案未封存"
    if data["regrade_verified"]:
        status += " · 已核对复判"
    footer = f"\n\n---\n\n{status} · 证据摘要 `{data['evidence_sha256']}`\n"
    files = {name: body + footer for name, body in files.items()}
    payload = json.dumps(
        dict(
            summary=data,
            rows=rows,
            claims=claims,
            dimensions=DIMENSIONS,
            indicators=INDICATORS,
            checks=CHECKS,
            guide=GUIDANCE,
            labels=LABELS,
            modes=MODES,
            types=TYPES,
            status=status,
            notes=NOTES,
        ),
        ensure_ascii=False,
        allow_nan=False,
    )
    for c in "<>&":
        payload = payload.replace(c, f"\\u{ord(c):04x}")
    template = Path(__file__).with_name("knowledge.html").read_text(encoding="utf8")
    files["report.html"] = template.replace("__KNOWLEDGE_DATA__", payload)
    return files
