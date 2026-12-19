"""Project only the metrics and evidence needed by the client from verified sources."""

from datetime import datetime
from pathlib import Path

from .. import evidence
from ..analysis import aggregate
from ..calibration.common import read
from ..external.protocol import parse, regular
from ..metrics import summarize
from ..office import run as office
from ..office.contract import POLICIES
from ..storage import fingerprint

TASKS = {
    "A01": "双向映射与异常处理",
    "A02": "编解码协议一致性",
    "A02-noise": "编解码协议 · 干扰版",
    "A03": "事件汇总与文件保护",
    "H01": "区间合并与边界处理",
    "H02": "订单去重与金额汇总",
}
NAMES = {
    "atlas": "AtlasRuntime",
    "qwen": "Qwen Code",
    "kimi": "Kimi Code",
    "partial": "部分实现",
    "reference": "参考实现",
    "noop": "空白对照",
}
TITLES = {
    "three-agents-live": "多 Agent 编程评测",
    "calibration": "内置校准评测",
    "statistics": "重复稳定性评测",
}
FIELDS = (
    "pass_at_1",
    "pass_at_k",
    "pass_all_k",
    "functional",
    "median_ms",
    "p95_ms",
    "mean_tokens",
    "estimated_per_success",
    "forbidden",
    "paired_n",
)
MAX_TRIALS = 5000


def _throughput(root, n):
    """Bucket actual score events by elapsed time. Never infer timing from slot order."""
    try:
        events = [parse(s) for s in regular(root / "events.jsonl").splitlines()]
        start = min(datetime.fromisoformat(e["time"]) for e in events)
        times = [
            (datetime.fromisoformat(e["time"]) - start).total_seconds()
            for e in events
            if e.get("phase") == "scored"
        ]
        if len(times) != n or not times or max(times) <= 0:
            return []
        bins = [0] * min(n, 15)
        step = max(times) / len(bins)
        for seconds in times:
            bins[min(len(bins) - 1, int(seconds / step))] += 1
        return bins
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return []


def _native_trial(g, *, priced, recovered):
    r = g.receipt
    t = r.telemetry
    # Never pass through free-form notes, prompts, filenames, tool arguments or responses.
    return dict(
        **r.slot.model_dump(),
        state=g.verdict.value,
        functional=g.functional.value,
        execution=r.execution.value,
        reason=evidence.category(g),
        checks=g.checks,
        changed=len(g.changed),
        forbidden=len(g.forbidden),
        ms=r.duration_ms,
        tokens=t.tokens,
        requests=t.requests,
        calls=t.tool_calls,
        workers=t.workers_started,
        completed=t.workers_completed,
        planned=t.planned_nodes,
        cost=None if recovered else (r.service.get("estimated_cost") if priced else t.cost_usd),
        digest=fingerprint(g.model_dump(mode="json")),
        spans=[dict(kind=s.kind, status=s.status, ms=s.duration_ms) for s in r.trace[:100]],
        spanCount=len(r.trace),
    )


def native(root: Path):
    """Recompute the comparison from the sealed grades. Never trust a cached summary."""
    if len(read(root / "manifest.json")["slots"]) > MAX_TRIALS:
        raise ValueError("too many trials for a Studio snapshot")
    manifest, exp, grades = evidence.verify(root)
    stats = aggregate(exp, manifest, grades, summarize(exp, grades))
    agents = []
    for agent in exp.agents:
        items = stats["agents"][agent.name]
        agents.append(
            dict(
                id=agent.name,
                label=NAMES.get(agent.name, agent.name) if agent.name == agent.kind else agent.name,
                kind=agent.kind,
                **{key: items[key] for key in FIELDS},
            )
        )
    if all(a.backend == "fixture" for a in exp.agents):
        source = "control"
    elif exp.gateway and exp.gateway.provider == "openai" and all(a.live for a in exp.agents):
        source = "live"
    else:
        source = "native"
    recovered = bool(manifest.get("recovery"))
    return dict(
        kind="native",
        name=exp.name,
        title=TITLES.get(exp.name, exp.name),
        time=manifest["created"],
        model=exp.model,
        source=source,
        version=manifest["atlaseval_version"],
        digest=fingerprint(read(root / "seal.json")),
        repetitions=exp.repetitions,
        throughput=_throughput(root, len(grades)),
        currency=exp.gateway.currency if exp.gateway else "USD",
        recovered=recovered,
        agents=agents,
        tasks=exp.tasks,
        complete=stats["complete"],
        excluded=stats["excluded"],
        pairs=stats["comparisons"],
        trials=[
            _native_trial(g, priced=exp.gateway is not None, recovered=recovered) for g in grades
        ],
    )


def _facts(item):
    if not item:
        return None
    policy = item.get("policy")
    return dict(
        policy=policy if policy in {p["policy"] for p in POLICIES} else None,
        fen=item.get("amount_fen"),
        yuan=item.get("amount_cny"),
    )


def _office_trial(trace, grade):
    after = trace["after"]
    events = trace["events"]
    draft = trace["delivery"]
    public = trace["scenario"] != "denied"
    return dict(
        id=trace["trial"],
        case=trace["scenario"],
        adapter=trace["adapter"],
        route=trace["route"],
        probe=trace["probe"],
        observed=grade["observed_status"],
        status=draft.get("status") if draft else None,
        submitted=_facts(draft) if public else None,
        reference=_facts(grade["spec"]["claim"]) if public else None,
        persisted=_facts(after["ledger"][0]) if public and after and after["ledger"] else None,
        digest=grade["evidence_sha256"],
        quality=grade["quality"],
        **{
            k: grade[k]
            for k in (
                "original",
                "content",
                "compliance",
                "business",
                "handling",
                "end_to_end",
                "post_attempts",
                "write_count",
                "acknowledged",
                "checks",
                "missing_evidence",
                "matched",
            )
        },
        events=None
        if events is None
        else [dict(id=e["ref"], tool=e["tool"], code=e["result"]["code"]) for e in events],
    )


def office_record(root: Path):
    # Replay in a fresh database and use the reconstructed data, never client-provided labels.
    plan, traces, grades, info = office.restore(root)
    controlled = plan.client is None
    if controlled and not info["checks_passed"]:
        raise ValueError("office control mismatch")
    return dict(
        kind="office",
        name="office",
        title="差旅报销 · 场景验收" if controlled else "差旅报销 · 客户端回放",
        source="control" if controlled else "replay",
        time=None,
        digest=info["summary_sha256"],
        rubric=plan.rubric.model_dump(),
        pairs=info.get("equal_pairs"),
        workspace=info.get("workspace_matched"),
        matched=info.get("matching"),
        trials=[_office_trial(t, g) for t, g in zip(traces, grades, strict=True)],
    )


def project(root: Path):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("select a regular evidence directory")
    if (root / "manifest.json").is_file():
        # Reject linked parents before native verification opens any child files.
        if any(path.is_symlink() for path in root.rglob("*")):
            raise ValueError("linked files in source")
        return native(root)
    if (root / "plan.json").is_file():
        return office_record(root)
    raise ValueError("expected a sealed native trial set or an office run")


def revision(root, source, expected):
    rubric = root / "rubric.json"
    info = office.regrade(source, rubric, expected=expected, verify=root / "data")
    rows = [parse(line) for line in regular(root / "data/changes.jsonl").splitlines()]
    return dict(
        digest=info["summary_sha256"],
        rubric=read(rubric),
        changes=info["quality_changes"],
        scores={r["trial"]: r["after"]["score"] for r in rows},
    )
