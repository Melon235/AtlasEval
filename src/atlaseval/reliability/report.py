"""Render the same comparison tables in readable offline and machine formats."""

from html import escape

from ..external.core import _json
from ..external.protocol import check_files, jsonl, save_new
from ..external.report import STYLE, pct
from ..storage import fingerprint, sha

REASONS = {
    "incomplete": "存在未知或待判结果",
    "shared_inputs_or_templates": "多个问题共享输入或模板",
    "few_problems": "不足 5 个完整问题",
    "single_sample": "仅有一轮，无法判断稳定性",
    "unverified_conditions": "缺少原生运行条件",
    "unverified_model": "返回模型未完全核实",
}
AXES = {"difficulty": "难度", "capability": "能力", "split": "分组"}
LEVEL = {
    "easy": "简单",
    "medium": "中等",
    "hard": "困难",
    "unrated": "未标注",
    "development": "开发集",
    "holdout": "留出集",
}
EXTRA = """
h2,h3,summary{overflow-wrap:anywhere}h3{font-size:15px;margin:20px 0 8px}
summary{cursor:pointer;font-weight:650;color:#166761;padding:16px 0 0}
section b{font-weight:650;color:#0f655e}
header b{font-weight:660;color:#aeefe2}
header,section{box-shadow:0 2px 6px #13334a08}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px}
.tiles div{background:#f0f6f6;border-radius:10px;padding:12px;color:#425b69;font-size:13px}
.tiles b{display:block;font-size:21px;font-variant-numeric:tabular-nums}
"""


def pp(value):
    return "—" if value is None else f"{100 * value:+.2f} pp"


def number(value):
    return "—" if value is None else f"{value:.4g}"


def page(title, subtitle, body, digest, *, version="0.12"):
    # Archived judge/reliability pages are verified byte for byte.
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>AtlasEval · {escape(title)}</title><style>{STYLE}{EXTRA}</style></head>
<body><main><header><small>ATLAS EVAL　 /　 {escape(version)}</small><h1>{escape(title)}</h1>
<p>{escape(subtitle)}</p></header>{body}
<footer>证据摘要　{digest}<br>仅供人工复核，所有记录均保持原判。</footer></main></body></html>
""".encode()


def table(headers, rows):
    def cells(tag, values):
        return "<tr>" + "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values) + "</tr>"

    return (
        '<div class="scroll"><table><thead>'
        + cells("th", headers)
        + "</thead><tbody>"
        + "".join(cells("td", r) for r in rows)
        + "</tbody></table></div>"
    )


def tiles(items):
    return (
        '<div class="tiles">'
        + "".join(f"<div>{escape(k)}<b>{escape(str(v))}</b></div>" for k, v in items)
        + "</div>"
    )


def _title(p, side):
    name = p[side]
    info = p[side + "_identity"]
    version = info.get("version") or (info.get("identity_sha256") or "")[:10]
    return name + (f" · {version[:12]}" if version else "")


def _tables(p):
    o = p["overall"]
    yield (
        "重复稳定性",
        ["组别", "判分 / 计划", "完整重复题", "有波动的题", "轮间平均差", "曾获满分", "始终满分"],
        [
            [
                label,
                f"{s['scored']} / {s['planned']}",
                s["repeated_tasks"],
                pct(s["variable_rate"]),
                pct(s["repeat_gap"]),
                pct(s["any_full_rate"]),
                pct(s["all_full_rate"]),
            ]
            for label, s in [("基线", o["baseline"]), ("候选", o["candidate"])]
        ],
    )
    yield (
        "分层覆盖与表现",
        ["维度", "分层", "配对问题", "基线覆盖", "候选覆盖", "基线均分", "候选均分", "差值"],
        [
            [
                AXES[r["axis"]],
                LEVEL.get(r["label"], r["label"]),
                f"{r['paired']} / {r['problems']}",
                pct(r["baseline"]["coverage"]),
                pct(r["candidate"]["coverage"]),
                pct(r["baseline"]["score"]),
                pct(r["candidate"]["score"]),
                pp(r["delta"]),
            ]
            for r in p["strata"]
        ],
    )
    order = sorted(
        p["tasks"].items(), key=lambda t: (t[1]["delta"] is None, t[1]["delta"] or 0, t[0])
    )
    yield (
        "逐题变化与证据",
        ["题目", "基线", "候选", "差值", "基线试次", "候选试次", "缺失原因"],
        [
            [
                k,
                pct(t["baseline"]["mean"]),
                pct(t["candidate"]["mean"]),
                pp(t["delta"]),
                ", ".join(t["baseline"]["refs"]),
                ", ".join(t["candidate"]["refs"]),
                ", ".join(sorted(set(t["baseline"]["missing"]) | set(t["candidate"]["missing"])))
                or "—",
            ]
            for k, t in order
        ],
    )


def _interpret(p):
    if p["inference_blocked"]:
        return "仅作描述。" + "，".join(REASONS[r] for r in p["inference_blocked"]) + "。"
    if p["p_sign"] is None:
        return "完整问题全部打平，符号检验没有可用的非平局。"
    state = "胜负方向存在显著差异" if p["significant"] else "尚无充分证据判断胜负方向有差异"
    tail = "所有问题差值相同，省略退化区间。" if p["constant_delta"] else ""
    return (
        f"双侧符号检验 p = {number(p['p_sign'])}，Holm 校正后 p = {number(p['p_holm'])}。"
        f"{state}。{tail}"
    )


def _fact(summary, p, text):
    refs = [
        f"{side}/{ref}"
        for side in ("baseline", "candidate")
        for t in p["tasks"].values()
        for ref in t[side]["refs"]
    ]
    return dict(
        schema="atlaseval.knowledge.v1",
        kind="fact",
        topic="reliability",
        auto_apply=False,
        id="K-" + fingerprint([summary["evidence_sha256"], p])[:20],
        evidence_sha256=summary["evidence_sha256"],
        baseline=p["baseline"],
        candidate=p["candidate"],
        baseline_source=summary["baseline_source"],
        candidate_source=summary["candidate_source"],
        statement=text,
        refs=refs,
        delta=p["overall"]["delta"],
        ci95=p["ci95"],
        p_holm=p["p_holm"],
        regressions=p["regressions"],
        excluded=p["excluded"],
    )


def render(summary, trials):
    source = summary["baseline_source"]
    status = (
        "合成或离线验收，仅验证流程"
        if source["simulated"]
        else (
            "上游成绩导入，运行条件依赖原始记录" if source["kind"] == "import" else "已复核封存记录"
        )
    )
    subtitle = f"{source['suite']}　·　每题 {source['samples']} 轮　·　{status}"
    title = "配对比较与回归分析"
    html, md, facts = [], [f"# {title}", subtitle], []
    for p in summary["comparisons"]:
        o = p["overall"]
        heading = _title(p, "baseline") + " → " + _title(p, "candidate")
        interval = " ~ ".join(pp(x) for x in p["ci95"]) if p["ci95"] else "—"
        items = [
            ("基线均分", pct(o["baseline"]["score"])),
            ("候选均分", pct(o["candidate"]["score"])),
            ("候选 − 基线", pp(o["delta"])),
            ("配对问题", f"{o['paired']} / {o['problems']}"),
            ("胜 / 平 / 负", f"{p['wins']} / {p['ties']} / {p['losses']}"),
        ]
        note = (
            f"退步 {len(p['regressions'])} 题，改善 {len(p['gains'])} 题。"
            f"差值的 95% 区间为 {interval}。" + _interpret(p)
        )
        facts.append(_fact(summary, p, f"{heading}，完整问题平均差值 {pp(o['delta'])}。{note}"))
        html.append(f"<section><h2>{escape(heading)}</h2>{tiles(items)}<p>{escape(note)}</p>")
        md.extend(["## " + heading, "　".join(f"{k} {v}" for k, v in items), note])
        for i, (caption, headers, data) in enumerate(_tables(p)):
            content = table(headers, data)
            html.append(
                f"<details><summary>{caption}</summary>{content}</details>"
                if i == 2
                else f"<h3>{caption}</h3>{content}"
            )
            lines = [headers, ["---"] * len(headers), *data]
            md.extend(
                [
                    "### " + caption,
                    "\n".join("| " + " | ".join(map(str, line)) + " |" for line in lines),
                ]
            )
        html.append("</section>")
    guide = (
        "差值以百分点（pp）表示。均分只使用双方都完整的问题，同题先平均各轮，再在问题内平均变体。"
        "覆盖率以计划试次为分母。稳定性只统计各组自身完整的题，轮间平均差取同题两轮得分的绝对差。"
        "95% 区间按问题重采样。符号检验只检验非平局的胜负方向，按本次候选数做 Holm 校正。"
        "分层结果仅作描述，缺失值用 — 表示。"
    )
    html.append(f"<section><h2>如何阅读</h2><p>{guide}</p></section>")
    md.extend(["## 如何阅读", guide, "证据摘要 " + summary["evidence_sha256"]])
    return {
        "summary.json": _json(summary),
        "trials.jsonl": jsonl(trials),
        "knowledge.jsonl": jsonl(facts),
        "report.md": ("\n\n".join(md) + "\n").encode(),
        "report.html": page(title, subtitle, "".join(html), summary["evidence_sha256"]),
    }


def publish(result, *, out=None, verify=None, expected=None):
    if bool(out) == bool(verify):
        raise ValueError("provide either --out or --verify")
    files = render(*result)
    digest = sha(files["summary.json"])
    if expected and digest != expected:
        raise ValueError("pinned report digest mismatch")
    if verify:
        check_files(verify, files)
    else:
        save_new(out, files)
    summary = result[0]
    return dict(
        complete=summary["complete"],
        has_regression=summary["has_regression"],
        pairs=len(summary["comparisons"]),
        summary_sha256=digest,
        report=str((out or verify) / "report.html"),
    )
