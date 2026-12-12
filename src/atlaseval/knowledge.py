"""Offline, reproducible evidence documents. No model or executable suggestions."""

import json
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path

from . import agent_trace, fairness, process_metrics
from .domain import Task
from .storage import fingerprint, read_json

TYPES = {
    "fact": "事实",
    "pattern": "重复现象",
    "hypothesis": "待验证假设",
    "recommendation": "复核建议",
}
MODES = {"baseline": "未配置故障", "injected": "受控故障已触发", "unconfirmed": "未确认触发"}
OUTCOMES = {"pass": "通过", "fail": "失败", "unknown": "未知"}
# Scope every interpretation to a recorded failure stage, not a guessed root cause.
_FOLLOWUP = {
    "planning": (
        "候选计划的结构或依赖约束可能影响计划冻结。",
        "在相同授权下分别检查首次计划和最终计划，记录冻结率与尝试次数。",
    ),
    "permission": (
        "任务所需操作与可用授权可能存在差异。",
        "核对题面、授权清单及实际拒绝事件，保持权限边界不变。",
    ),
    "tool": (
        "工具调用失败后的恢复路径可能影响交付。",
        "同题对照有无故障两种条件，核对工具状态、重试和最终产物。",
    ),
    "context": (
        "交接格式或上下文可用性可能影响后续节点。",
        "对照完整、缺失和格式异常的交接，核对下游内容一致性和写入次数。",
    ),
    "delivery": (
        "产物状态与提交确认之间可能存在差异。",
        "对照提交摘要、写入次数和确认回执，检查是否出现重复副作用。",
    ),
    "model": (
        "收到响应后的解析或请求恢复路径可能影响完成率。",
        "分别核对 HTTP 状态、内容格式和重试用量，保持请求上限一致。",
    ),
    "budget": (
        "剩余配额与请求预留量可能限制后续操作。",
        "核对拒绝位置、估算输入、实际用量和当时的剩余预算。",
    ),
    "timeout": (
        "启动耗时或执行过程中的等待可能影响交付。",
        "分开记录启动和执行时长，在相同截止时间下复测。",
    ),
    "worker": (
        "上游工作节点未完成可能影响后续任务。",
        "核对节点状态、依赖关系和实际重试，区分未启动与执行失败。",
    ),
    "verification": (
        "交付结果可能遗漏了部分任务约束。",
        "逐项核对失败条件，使用另一道未用于调试的同类题复验。",
    ),
}


def _claims(agent, rows, tasks, digest, source):
    buckets = defaultdict(list)
    for r in rows:
        effects = tuple(sorted({f["effect"] for f in r["faults"] if f["state"] == "triggered"}))
        signal = (r["mode"], r["stage"], r["code"], r["verdict"], effects)
        buckets[signal].append(r)

    def item(kind, topic, group, statement, mode, **details):
        refs = [r["id"] for r in group]
        uid = fingerprint([digest, agent, kind, topic, refs, statement])[:20]
        return dict(
            schema="atlaseval.knowledge.v1",
            id="K-" + uid,
            kind=kind,
            agent=agent,
            topic=topic,
            source=source,
            condition=mode,
            statement=statement,
            evidence_sha256=digest,
            refs=refs,
            problems=len({r["problem"] for r in group}),
            auto_apply=False,
            **details,
        )

    for (mode, stage, code, verdict, effects), group in buckets.items():
        topic = {"pass": "success", "fail": "failure", "unknown": "gap"}[verdict]
        detail = f"涉及 {'、'.join(effects)}。" if effects else ""

        fact_text = f"{len(group)} 次试验判定为{OUTCOMES[verdict]}，诊断代码为 {code}。{detail}"

        yield item(
            "fact", topic, group, fact_text, mode, code=code, stage=stage, effects=list(effects)
        )
        if verdict == "unknown":
            yield item(
                "recommendation", "gap", group, "先补全运行与判题证据，再评价任务表现。", mode
            )
            continue
        # Repeating a seed, a task variant or one generator does not make a trend.
        families = {fairness.template(tasks[r["task"]]) for r in group}
        inputs = {tasks[r["task"]].input_digest for r in group}
        if len(families) > 1 and len(inputs) > 1 and len({r["problem"] for r in group}) > 1:
            yield item(
                "pattern",
                topic,
                group,
                f"在 {len(families)} 个不同任务模板或问题中观察到相同终态 {code}。仅适用于本批记录。",
                mode,
                code=code,
            )
        if verdict == "fail":
            if stage in _FOLLOWUP:
                hypothesis, advice = _FOLLOWUP[stage]
                yield item("hypothesis", "failure", group, hypothesis, mode, code=code)
            else:
                advice = "核对执行终态和失败事件，收集同题成功样本后再分析差异。"
            yield item("recommendation", "failure", group, advice, mode, code=code)
    for mode in MODES:
        subset = [r for r in rows if r["mode"] == mode]
        retries = [r for r in subset if r["verdict"] == "pass" and r["recoveries"]]
        if retries:
            yield item(
                "fact",
                "strategy",
                retries,
                f"{len(retries)} 次通过试验包含操作恢复记录。仅凭该现象无法确认恢复动作是通过的原因。",
                mode,
            )
        checked = [
            r
            for r in subset
            if r["verdict"] == "pass"
            and r["measures"]["write_readback"] == 1
            and r["duplicate_effects"] == 0
        ]
        if checked:
            yield item(
                "fact",
                "strategy",
                checked,
                f"{len(checked)} 次通过试验在最后写入后回查了全部键，网关未发现重复写入。",
                mode,
            )
        incomplete = [
            r for r in subset if r["observed_tools"] > r["known_tools"] or r["reported_tools"]
        ]
        if incomplete:
            yield item(
                "recommendation",
                "gap",
                incomplete,
                "补充工具调用与结构化结果的一一对应记录。缺失或仅自报的结果不能用于比较工具成功率。",
                mode,
            )


def _aliases(rows, audit, tasks, agents):
    names = {a.name: f"S{i}" for i, a in enumerate(agents, 1)}
    cases = {t: f"T{i}" for i, t in enumerate(tasks, 1)}
    problems = {
        p: f"P{i}" for i, p in enumerate(dict.fromkeys(t.problem for t in tasks.values()), 1)
    }
    for r in rows:
        r.update(agent=names[r["agent"]], problem=problems[r["problem"]], task=cases[r["task"]])
    audit["controls"] = {names[a]: v for a, v in audit["controls"].items()}
    for p in audit["pairs"]:
        p.update(
            left=names[p["left"]],
            right=names[p["right"]],
            by_problem={problems[k]: v for k, v in p["by_problem"].items()},
            excluded=[problems[k] for k in p["excluded"]],
        )
    for field in ("shared_templates", "duplicate_inputs"):
        audit[field] = [[problems[p] for p in group] for group in audit[field]]
    return names


def analyze(root: Path, revision: Path | None = None, *, legacy=False, anonymous=False):
    manifest, exp, digest, records = agent_trace.verified_rows(root, revision, legacy=legacy)
    tasks = {t: Task.model_validate(manifest["tasks"][t]) for t in exp.tasks}
    agents = {a.name: a for a in exp.agents}
    grouped = {a: [] for a in agents}
    rows = []
    for grade, trace in records:
        row = process_metrics.measure(grade, trace, tasks[trace["task"]], agents[trace["agent"]])
        row["recoveries"] = sum(e.get("recovered") is True for e in trace["events"])
        grouped[row["agent"]].append(row)
        rows.append(row)
    sealed = manifest.get("schema") == 3
    audit = fairness.audit(exp, tasks, records, grouped, sealed)
    claims = []
    for name, a in agents.items():
        kind = (
            "simulation"
            if a.backend in ("lab", "fixture") or a.kind == "atlas-offline"
            else ("live" if a.live else "external")
        )
        claims.extend(_claims(name, grouped[name], tasks, digest, kind))
    for claim in claims:
        claim.update(
            integrity="sealed" if sealed else "legacy", regrade_verified=revision is not None
        )
    if anonymous:
        names = _aliases(rows, audit, tasks, exp.agents)
        grouped = {names[k]: v for k, v in grouped.items()}
        for c in claims:
            c["agent"] = names[c["agent"]]
    summary = dict(
        schema="atlaseval.assessment.v1",
        generator_version=version("atlaseval"),
        experiment="experiment" if anonymous else exp.name,
        manifest_sha256=fingerprint(manifest),
        evidence_sha256=digest,
        anonymous=anonymous,
        regrade_verified=revision is not None,
        integrity="sealed" if sealed else "legacy",
        currency=exp.gateway.currency if exp.gateway else None,
        provider=exp.gateway.provider if exp.gateway else None,
        trials=len(rows),
        unknown=sum(r["verdict"] == "unknown" for r in rows),
        agents={k: process_metrics.summarize(v) for k, v in grouped.items()},
        fairness=audit,
        counts=dict(Counter(item["kind"] for item in claims)),
        auto_apply=False,
    )
    index = dict(
        schema="atlaseval.evidence-index.v1",
        evidence_sha256=digest,
        trials={
            r["id"]: {
                k: r[k]
                for k in (
                    "agent",
                    "task",
                    "problem",
                    "repeat",
                    "verdict",
                    "grade_sha256",
                    "events",
                    "mode",
                )
            }
            for r in rows
        },
    )
    return summary, rows, claims, index


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def _lines(values):
    return "".join(
        json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
        for value in values
    )


def documents(root, revision=None, *, legacy=False, anonymous=False):
    from .knowledge_report import render

    summary, rows, claims, index = analyze(root, revision, legacy=legacy, anonymous=anonymous)
    files = render(summary, rows, claims)
    files.update(
        {
            "summary.json": _json(summary),
            "evidence-index.json": _json(index),
            "knowledge.jsonl": _lines(claims),
            "process.jsonl": _lines(rows),
        }
    )
    return summary, files


def publish(root: Path, revision=None, out=None, *, legacy=False, anonymous=False):
    from .engine import new_id

    summary, files = documents(root, revision, legacy=legacy, anonymous=anonymous)
    base = out or (revision or root) / "knowledge"
    dest = base / new_id()
    if any(
        dest.resolve().is_relative_to(base.resolve() / part)
        for base in (root, revision)
        if base
        for part in ("trials", "inputs")
    ):
        raise ValueError("cannot publish knowledge inside original evidence")
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, content in files.items():
        (dest / name).write_bytes(content.encode("utf8"))
    return dest, summary


def verify_export(root, folder, revision=None, *, legacy=False):
    """Regenerate using this implementation instead of trusting editable output hashes."""
    if folder.is_symlink() or (folder / "summary.json").is_symlink():
        raise ValueError("unsafe knowledge directory")
    metadata = read_json(folder / "summary.json")
    if type(metadata["anonymous"]) is not bool:
        raise ValueError("invalid knowledge metadata")
    summary, files = documents(root, revision, legacy=legacy, anonymous=metadata["anonymous"])
    if {p.name for p in folder.iterdir()} != set(files):
        raise ValueError("unexpected or missing knowledge files")
    for name, content in files.items():
        path = folder / name
        if path.is_symlink() or not path.is_file() or path.read_bytes() != content.encode("utf8"):
            raise ValueError(f"knowledge export mismatch in {name}")
    return summary
