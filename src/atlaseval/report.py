"""Render the same result in machine-readable and human-readable forms."""

import json
from html import escape
from pathlib import Path

from .analysis import aggregate
from .domain import Experiment, Grade, Slot
from .metrics import summarize
from .storage import read_json, write_json


def pct(n):
    return "—" if n is None else f"{100 * n:.1f}%"


def number(n):
    return "—" if n is None else f"{n:,.2f}".removesuffix(".00")


def md(x):
    return str(x).replace("|", "&#124;").replace("<", "&lt;").replace("\n", " ")


STYLE = """
:root{font:15px system-ui,sans-serif;background:#f4f6f7;color:#162936}
body{max-width:1150px;margin:4% auto;padding:0 3%}
header{display:flex;align-items:baseline;justify-content:space-between;gap:2em;flex-wrap:wrap}
b{color:#007061}h1{font-size:32px;letter-spacing:-1px;margin:8px 0}h2{font-size:19px;margin:32px 0 12px}
small,p{color:#4f6272}section{background:white;border:1px solid #dae2e6;border-radius:10px;overflow:auto}
table{border-collapse:collapse;width:100%;text-align:left;font-variant-numeric:tabular-nums;white-space:nowrap}
td,th,summary{padding:14px 16px}th{font-size:13px;background:#e8eef1}td,details{border-top:1px solid #ebeff1}
details:first-child{border:0}summary{cursor:pointer}summary:hover{background:#eff5f7}
.pass{color:#006b5e}.fail{color:#b43529}.unknown{color:#81570b}
code{font-size:13px}pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 16px 24px}
a{color:#18617b}details a{padding:16px}
"""


def calculate(manifest: dict, output: Path):
    exp = Experiment.model_validate(manifest["experiment"])
    grades = []
    for s in manifest["slots"]:
        slot = Slot.model_validate(s)
        path = output / "trials" / slot.id / "grade.json"
        if path.exists():
            g = Grade.model_validate(read_json(path))
            if g.receipt.slot != slot:
                raise ValueError("trial identity mismatch")
            grades.append(g)
    summary = aggregate(exp, manifest, grades, summarize(exp, grades))
    return exp, grades, summary


def render(root: Path, output: Path | None = None) -> dict:
    output = output or root
    manifest = read_json(root / "manifest.json")
    exp, grades, summary = calculate(manifest, output)
    k = exp.repetitions
    label = (
        "真实模型试跑 · 配置差异需复核"
        if exp.gateway and exp.gateway.provider == "openai"
        else "合成模型与工具 · 模拟费用"
        if exp.gateway
        else "外部 Agent 试验 · 自报遥测"
        if any(a.kind in {"command", "http"} for a in exp.agents)
        else "离线校准 / 接口验收 · 不代表模型能力"
    )
    note = f"{label} · {len(grades)} / {len(manifest['slots'])} 项已记录 · {len(summary['complete'])} 个完整配对问题"
    rule = "功能率和通过率仅统计完整配对组。通过、失败、未知含所有计划项。耗时含后端启动与清理。— 表示证据不足。"
    if exp.gateway:
        budget = summary["budget"]
        note += f" · {exp.gateway.currency} 已知用量估算 {budget['known_cost']:.6f}"
        if budget["unpriced"]:
            note += f" · {budget['unpriced']} 项费用未知"
    if manifest.get("isolate_usage"):
        note += " · 启用用量隔离"
    if link := manifest.get("recovery"):
        summary["recovery"] = link
        note += f" · 第 {link['generation']} 次续测，保留 {len(link['reused'])} 项，补测 {len(link['selected'])} 项"
        if link["parent_engine_digest"] != manifest["engine_digest"]:
            note += " · AtlasEval 版本已变化"
        if exp.gateway:
            from .budget import _SCALE

            current = read_json(root / "budget.json")
            prior = link["prior_units"] / _SCALE
            summary["budget"].update(
                prior_charges=prior,
                new_known_cost=current["spent_estimate"],
                remaining_run_limit=current["limit"],
                reconciliation_needed=current["uncertain"],
                cumulative_known_cost=round(prior + current["spent_estimate"], 10),
            )
            note += f" · 上述估算仅统计当前矩阵。前期已计 {prior:.6f}，本轮新增已知估算 {current['spent_estimate']:.6f}。跨轮不作单项成本排名。"
    if (
        exp.gateway
        and (root / "budget.json").is_file()
        and read_json(root / "budget.json").get("uncertain")
    ):
        note += " · 模型费用待核对"
    write_json(output / "summary.json", summary)
    if summary["excluded"]:
        note += " · 排除 " + ", ".join(summary["excluded"])
    title = exp.name
    page = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{title} · AtlasEval</title><style>{STYLE}</style><body>",
        f"<header><h1>{title}</h1><b>AtlasEval / 01</b></header><p>{escape(note)}</p>",
    ]
    lines = [f"# AtlasEval · {title}", "", note, ""]

    def table(title, headers, rows):
        page.append(
            f"<h2>{title}</h2><section><table><thead><tr>"
            + "".join(f"<th>{escape(h)}</th>" for h in headers)
            + "</tr></thead><tbody>"
        )
        lines.extend(
            ["## " + title, "", "| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
        )
        for row in rows:
            page.append("<tr>" + "".join(f"<td>{escape(str(x))}</td>" for x in row) + "</tr>")
            lines.append("| " + " | ".join(md(x) for x in row) + " |")
        page.append("</tbody></table></section>")
        lines.append("")

    headers = ["配置", "通过 / 失败 / 未知", "功能率", "pass@1"]
    if k > 1:
        headers.extend([f"pass@{k}", f"pass^{k}"])
    headers += [
        "越界",
        "干扰降幅",
        "中位 ms",
        "平均 Token",
        (exp.gateway.currency if exp.gateway else "USD") + " 估算 / 成功",
    ]
    rows = []
    for name, s in summary["agents"].items():
        row = [
            name,
            f"{s['passed']} / {s['failed']} / {s['unknown']}",
            pct(s["functional"]),
            pct(s["pass_at_1"]),
        ]
        if k > 1:
            row += [pct(s["pass_at_k"]), pct(s["pass_all_k"])]
        row += [
            s["forbidden"],
            pct(s["noise_drop"]),
            number(s["median_ms"]),
            number(s["mean_tokens"]),
            "—" if s["estimated_per_success"] is None else f"{s['estimated_per_success']:.6f}",
        ]
        rows.append(row)
    table("配对结果", headers, rows)
    page.append(f"<p>{rule}</p>")
    lines.extend([rule, ""])
    if exp.gateway and exp.gateway.thinking == "enabled":
        thinking = []
        for grade in grades:
            r = grade.receipt
            t = r.telemetry
            calls = [
                e
                for e in r.trace
                if e.source == "gateway" and e.kind == "model" and e.status == "ok"
            ]
            known = [e.reasoning_tokens for e in calls if e.reasoning_tokens is not None]
            observed = sum(e.reasoning_observed is True for e in calls)
            thinking.append(
                [
                    r.slot.id,
                    r.slot.agent,
                    r.slot.task,
                    f"{observed} / {len(calls)}" if calls else "—",
                    number(sum(known)) if known and len(known) == len(calls) else "—",
                    number(t.planned_nodes),
                    number(t.plan_waves),
                    number(t.workers_completed),
                    number(t.sealed_changes),
                ]
            )
        table(
            "思考用量与计划执行",
            [
                "试次",
                "配置",
                "任务",
                "观测到思考 / 成功请求",
                "思考 Token",
                "冻结节点",
                "波次",
                "完成节点",
                "封存改动",
            ],
            thinking,
        )
        note = (
            "思考 Token 已计入输出。单次请求可为零，明细不完整时不计算合计。未冻结的图没有节点数。"
        )
        page.append(f"<p>{note}</p>")
        lines.extend([note, ""])
    if any(s["behavior"] for _, s in summary["agents"].items()):
        indicators = {
            "tool_success": "工具成功",
            "repeated_call": "重复调用",
            "recovered_call": "重试恢复",
            "context_utilization": "上下文峰值占比",
            "cache_hit": "缓存命中",
            "worker_completion": "子任务完成",
            "fault_recovery": "故障后通过",
        }

        def estimate(row, key):
            stat = row["behavior"].get(key)
            return f"{pct(stat['mean'])} ({stat['n']})" if stat else "—"

        table(
            "行为指标与有效试次数",
            ["配置", *indicators.values(), "P95 ms", "Token / 成功"],
            [
                [
                    name,
                    *(estimate(row, key) for key in indicators),
                    number(row["p95_ms"]),
                    number(row["tokens_per_success"]),
                ]
                for name, row in summary["agents"].items()
            ],
        )
    table(
        "失败线索",
        ["配置", "观测标签及次数"],
        [
            [name, ", ".join(f"{k} × {v}" for k, v in row["diagnostics"].items()) or "—"]
            for name, row in summary["agents"].items()
        ],
    )
    if summary["curves"]:
        table(
            "预算曲线",
            ["配置系列", "Token 上限与通过率", "归一化 AUC"],
            [
                [
                    series,
                    " · ".join(f"{x} → {pct(y)}" for x, y in data["points"]),
                    pct(data["normalized_auc"]),
                ]
                for series, data in summary["curves"].items()
            ],
        )
    if summary["pareto"]:
        frontier = "通过率与单位成功成本的 Pareto 前沿　" + "、".join(summary["pareto"])
        page.append(f"<p>{escape(frontier)}</p>")
        lines.extend([frontier, ""])
    if summary["comparisons"]:
        table(
            "逐问题对照",
            ["左 − 右", "通过率差", "胜 / 平 / 负", "95% 区间（探索性）"],
            [
                [
                    f"{p['left']} − {p['right']}",
                    pct(p["delta"]),
                    f"{p['wins']} / {p['ties']} / {p['losses']}",
                    " ~ ".join(map(pct, p["ci95"])) if p["ci95"] else "—",
                ]
                for p in summary["comparisons"]
            ],
        )
    telemetry = []
    for grade in grades:
        r = grade.receipt
        m = r.telemetry
        if m.rounds is not None:
            telemetry.append(
                [
                    r.slot.id,
                    r.slot.agent,
                    *map(
                        number,
                        [
                            m.requests,
                            m.rounds,
                            m.workers_started,
                            m.workers_completed,
                            m.peak_workers,
                            m.handoff_reads,
                            m.main_peak_tokens,
                            m.child_input_tokens,
                        ],
                    ),
                ]
            )
    if telemetry:
        table(
            "Atlas 运行证据",
            [
                "试次",
                "配置",
                "模型请求",
                "委派轮数",
                "启动子任务",
                "完成子任务",
                "并发峰值",
                "交接读取",
                "Main 峰值 Token",
                "子任务输入 Token",
            ],
            telemetry,
        )
    lines.extend(["## 逐题证据", ""])
    page.append("<h2>逐题证据</h2><section>")
    for g in grades:
        r = g.receipt
        s = r.slot
        href = f"trials/{s.id}/grade.json"
        item = f"{s.id} · {s.task} / {s.agent} · #{s.repeat} · {r.execution} · {g.verdict}"
        lines.append(f"- [{item}]({href}) {md(g.reason)}")
        extras = ""
        for filename, link_label in (("analysis.json", "指标与诊断"), ("trace.jsonl", "事件轨迹")):
            if (output / "trials" / s.id / filename).is_file():
                extra = f"trials/{s.id}/{filename}"
                extras += f'<a href="{extra}">{link_label}</a>'
                lines[-1] += f" · [{link_label}]({extra})"
        detail = dict(
            checks=g.checks,
            changed=g.changed,
            forbidden=g.forbidden,
            telemetry=r.telemetry.model_dump(exclude_none=True),
            duration_ms=r.duration_ms,
        )

        evidence = escape(json.dumps(detail, indent=2, ensure_ascii=False))
        page.append(
            f'<details><summary class="{g.verdict}">{escape(item)}　{escape(g.reason)}</summary><a href="{href}">原始判分 JSON</a>{extras}<pre>{evidence}</pre></details>'
        )
    page.append("</section></body></html>")
    (output / "report.md").write_text("\n".join(lines) + "\n")
    (output / "report.html").write_text("\n".join(page))
    return summary
