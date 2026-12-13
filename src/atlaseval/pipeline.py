"""One evaluation generates an independently regraded, traceable decision package."""

from html import escape
from pathlib import Path

import yaml

from . import agent_trace, diagnosis, engine, evidence, knowledge, report, review, study
from .reliability import inputs, statistics
from .reliability.report import publish as reliability_report
from .storage import fingerprint, read_json, write_json
from .study_report import ACTIONS


def evaluate(exp, out: Path, *, live=False, allow_command=False, reviewer: Path | None = None):
    if not exp.study:
        raise ValueError("evaluate requires a predeclared study")
    if reviewer:
        if not live:
            raise ValueError("paid review requires --live and --reviewer")
        spec = review.Reviewer.model_validate(yaml.safe_load(reviewer.read_text()))
        if (
            not exp.gateway
            or not exp.gateway.budget_account
            or exp.gateway.budget_account != spec.gateway.budget_account
            or exp.gateway.currency != spec.gateway.currency
            or spec.gateway.provider != "openai"
            or exp.gateway.provider != "openai"
        ):
            raise ValueError("evaluation and live reviewer must use the same shared budget")
    root = engine.execute(exp, out, live=live, allow_command=allow_command)
    # No imported folders or grader scripts: only artifacts produced by this invocation.
    evidence.verify(root)
    report.render(root)
    revision = engine.regrade(root, trust_local=exp.verifier == "trusted")
    manifest, _, grades = evidence.verify(root, revision)
    report.render(root, revision)
    paired = study.publish(root, revision)
    reliability = reliability_report(
        statistics.compare(inputs.internal(root, revision)), out=root / "reliability"
    )
    diagnostic, _ = diagnosis.publish(root, revision)
    trace, trace_stats = agent_trace.publish(root, revision)
    package, assessment = knowledge.publish(root, revision)
    results = read_json(paired / "summary.json")
    evidence_id = results["evidence_sha256"]
    if read_json(diagnostic / "summary.json")["evidence_sha256"] != evidence_id:
        raise ValueError("diagnosis and study used different evidence")
    if trace_stats["evidence_sha256"] != evidence_id:
        raise ValueError("trace and study used different evidence")
    if assessment["evidence_sha256"] != evidence_id:
        raise ValueError("knowledge and study used different evidence")
    unknown = sum(g.verdict == "unknown" for g in grades)
    # Always leave a local handoff, even if an optional reviewer later fails.
    request = review.run_review(root)
    links = {
        "scores": "report.html",
        "reliability": "reliability/report.html",
        "regrade": str((revision / "report.html").relative_to(root)),
        "study": str((paired / "report.html").relative_to(root)),
        "decisions": str((paired / "decisions.jsonl").relative_to(root)),
        "knowledge": str((package / "report.html").relative_to(root)),
        "documents": str((package / "README.md").relative_to(root)),
        "trace": str((trace / "report.html").relative_to(root)),
        "diagnosis": str((diagnostic / "report.html").relative_to(root)),
        "request": str((request / "request.json").relative_to(root)),
    }
    decisions = []
    for d in results["decisions"]:
        all_pairs = d["comparisons"]["all"]
        decisions.append(
            dict(
                baseline=d["baseline"],
                candidate=d["candidate"],
                factor=d["factor"],
                state=d["state"],
                recommendation=ACTIONS[d["state"]],
                commits=d["commits"],
                regressions=all_pairs["regressions"],
                delta=all_pairs["delta"],
                held_out_delta=d["comparisons"]["holdout"]["delta"],
                auto_apply=False,
            )
        )
    summary = dict(
        schema="atlaseval.evaluation.v1",
        manifest_sha256=fingerprint(manifest),
        evidence_sha256=evidence_id,
        verified=len(grades),
        unknown=unknown,
        decisions=decisions,
        regrade_verified=True,
        reliability_sha256=reliability["summary_sha256"],
        auto_apply=False,
        links=links,
        review="exported",
    )
    write_json(root / "evaluation.json", summary)
    (root / "index.html").write_text(page(exp, summary, results["splits"]["all"]), encoding="utf8")
    if reviewer and not unknown:
        dest = review.run_review(root, config=spec, live=True)
        links["proposals"] = str((dest / "candidates.jsonl").relative_to(root))
        summary["review"] = "reviewed"
        write_json(root / "evaluation.json", summary)
        (root / "index.html").write_text(
            page(exp, summary, results["splits"]["all"]), encoding="utf8"
        )
    return root, summary


def page(exp, summary, arms):
    parts = []
    for d in summary["decisions"]:
        old, new = d["baseline"], d["candidate"]
        delta = d["delta"]
        gain = "证据不足" if delta is None else f"{100 * delta:+.1f} 个百分点"

        def label(name, commits=d["commits"]):
            commit = commits.get(name)
            return name + (f" · {commit[:12]}" if commit else "")

        parts.append(f"""<section><small>{escape(label(old))} → {escape(label(new))}</small>
        <h2>{gain}</h2><p>按独立问题等权计算 · 新增失败 {len(d["regressions"])} 次</p>
        <p>变更项 <code>{escape(d["factor"])}</code></p>
        <b>{escape(d["recommendation"])}</b></section>""")
    nav = {
        "scores": "原始成绩",
        "reliability": "统计与回归",
        "regrade": "复判",
        "study": "配对分析",
        "diagnosis": "故障诊断",
        "trace": "执行轨迹",
        "knowledge": "能力与公平性",
        "documents": "知识文档",
        "decisions": "判定记录",
        "request": "评审输入",
        "proposals": "模型建议",
    }
    links = "".join(f'<a href="{escape(v)}">{nav[k]}</a>' for k, v in summary["links"].items())
    rows = "".join(
        f"<tr><td>{escape(a)}</td><td>{r['planned']}</td><td>{r['passed']}</td><td>{r['failed']}</td><td>{r['unknown']}</td></tr>"
        for a, r in arms.items()
    )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>AtlasEval · {escape(exp.name)}</title><style>
    body{{max-width:900px;margin:5vh auto;padding:0 4%;font:16px/1.6 system-ui;color:#1d3840;background:#f2f6f5}}
    section,table{{background:white;border:1px solid #d2dfde;border-radius:12px;padding:20px;margin:20px 0}}
    h2{{margin:.4em 0}}small,code{{overflow-wrap:anywhere}}b,a{{color:#086957}}
    nav{{display:flex;flex-wrap:wrap;gap:1em}}table{{width:100%;text-align:right;padding:10px}}
    th,td{{padding:7px;overflow-wrap:anywhere}}td:first-child,th:first-child{{text-align:left}}
    </style><body><small>AtlasEval · 配对复验</small><h1>{escape(exp.name)}</h1>
    <p>{summary["verified"]} 次试验均已核对复判 · 未知 {summary["unknown"]} 次 · 仅供人工复核</p>
    <nav>{links}</nav>{"".join(parts)}
    <table><tr><th>组别</th><th>计划</th><th>通过</th><th>失败</th><th>未知</th></tr>{rows}</table>
    <p>配对差值仅使用证据完整的问题。版本差异不能证明具体机制已触发。</p>
    <small>证据摘要 {summary["evidence_sha256"]}</small></body></html>"""
