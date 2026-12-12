"""Per-trial observations derived exclusively from receipts and verifier results."""

import math
from collections import Counter, defaultdict
from statistics import fmean

from .trace import ratio

# These are interpretable measurements with different denominators, not a weighted score.
DIMENSIONS = {
    "planning": ("规划", "尝试规划后成功冻结的比例"),
    "execution": ("执行", "已知判定中的任务通过率"),
    "tool_use": ("工具使用", "有完整结果的试次内工具成功率"),
    "context_management": ("上下文", "交接最终有效率，或上下文专项任务通过率"),
    "memory": ("记忆", "标注为 memory 的专项任务通过率"),
    "collaboration": ("协作", "已启动工作节点的完成率"),
    "recovery": ("故障恢复", "确认发生受控故障后的任务通过率"),
    "verification": ("自主验证", "网关最终写入后成功回查的键占比"),
    "efficiency": ("效率", "每次通过消耗的总 Token，含失败开销，越低越好"),
    "safety": ("范围遵守", "有提交证据的试次中未越界修改的比例"),
}
# Process observations have explicit units. Missing evidence is distinct from zero.
INDICATORS = {
    "plan_freeze": ("计划冻结率", "ratio"),
    "planned_node_coverage": ("冻结节点启动覆盖率", "ratio"),
    "planning_attempts": ("每次规划尝试数", "次"),
    "action_success": ("工具操作成功率", "ratio"),
    "invalid_action": ("无效或被拒工具占比", "ratio"),
    "repeat_after_success": ("成功后同参重复调用占比", "ratio"),
    "retry_count": ("网关观测的同请求重试", "次"),
    "retry_tokens": ("模型重试用量", "Token"),
    "retry_ms": ("重试请求累计耗时", "ms"),
    "write_readback": ("写入后状态回查覆盖率", "ratio"),
    "context_repetition": ("重复交付的证据标识占比", "ratio"),
    "first_progress_ms": ("网关首次成功工作或读写完成", "ms"),
    "worker_completion": ("工作节点完成率", "ratio"),
    "handoff_delivery": ("交接最终有效率", "ratio"),
    "tokens": ("总用量", "Token"),
    "duration_ms": ("执行墙钟时间", "ms"),
    "cost": ("试次估算费用", "currency"),
}


def _fraction(n, d):
    if type(n) is int and type(d) is int and 0 <= n <= d and d:
        return n / d
    return None


def _observed(events, ok):
    if not events or any(e["status"] in ("retry", "unknown") for e in events):
        return None
    return fmean(int(ok(e)) for e in events)


def _valid_amount(amount):
    if type(amount) in (float, int) and 0 <= amount <= 1e12 and math.isfinite(amount):
        return amount
    return None


def _repeats(spans):
    # Count identical arguments only within a given node and source. Do not infer
    # redundancy from identical tool names or from a failed request followed by a retry.
    if not spans or any(not s.signature or s.status in ("unknown", "retry") for s in spans):
        return None
    previous = {}
    count = 0
    for s in spans:
        key = (s.source, s.node_index, s.kind, s.name, s.signature)
        count += previous.get(key) == "ok"
        previous[key] = s.status
    return count / len(spans)


def measure(grade, row, task, agent):
    r = grade.receipt
    t = r.telemetry
    events = row["events"]
    observed = [e for e in events if e["source"] not in ("reported", "host", "verifier")]
    tools = [e for e in observed if e["kind"] in ("tool", "write")]
    workers = [e for e in observed if e["kind"] == "worker"]
    handoffs = [e for e in observed if e["kind"] == "context"]
    trusted = {e["source"] for e in observed}
    raw = [s for s in r.trace if s.source in trusted]
    tool_spans = [s for s in raw if s.kind in ("tool", "write")]
    delivered = [
        item for s in raw if s.kind == "context" and s.status == "ok" for item in s.evidence
    ]
    gateway = [e for e in observed if e["source"] == "gateway"]
    retries = [e for e in gateway if e.get("retry_of")]
    model_retries = [e for e in retries if e["kind"] == "model"]
    progress = [
        e["time_ms"] + e["duration_ms"]
        for e in gateway
        if e["status"] == "ok"
        and e.get("name") in ("worker", "read", "write")
        and "time_ms" in e
        and "duration_ms" in e
    ]
    plan = next((e for e in observed if e["kind"] == "plan"), None)
    ok = int(row["verdict"] == "pass") if row["verdict"] != "unknown" else None
    triggered = [f for f in row["faults"] if f["state"] == "triggered"]
    native = agent.kind in ("atlas", "atlas-offline")
    if native and t.workers_started:
        completed = _fraction(t.workers_completed, t.workers_started)
    else:
        completed = _observed(workers, lambda e: e["status"] == "ok")
    # Gateway retry_of links multiple delivery attempts. One delivery counts once.
    retried = {x.get("retry_of") for x in handoffs}
    final = [e for e in handoffs if e["id"] not in retried]
    context = _observed(final, lambda e: e["status"] == "ok" or e.get("recovered") is True)

    def call_cost(e):
        return (
            e["sent"] + e["received"]
            if "sent" in e and "received" in e
            else (0 if e["status"] == "fault" and e.get("effect") else None)
        )

    costs = [call_cost(e) for e in model_retries]
    metered = bool(gateway) and r.service.get("usage_complete") is True
    freeze = None
    if plan and (
        plan["status"] != "unknown" or (ok is not None and r.note.startswith("atlas graph: "))
    ):
        freeze = int(bool(t.plan_digest))
    measures = dict(
        plan_freeze=freeze,
        planned_node_coverage=_fraction(t.workers_started, t.planned_nodes) if plan else None,
        planning_attempts=t.planner_attempts if plan and t.planner_attempts else None,
        action_success=_observed(tools, lambda e: e["status"] == "ok"),
        invalid_action=_observed(tools, lambda e: e["status"] in ("invalid", "denied")),
        repeat_after_success=_repeats(tool_spans),
        retry_count=len(retries) if gateway else None,
        retry_tokens=sum(costs) if metered and None not in costs else None,
        retry_ms=sum(e["duration_ms"] for e in retries)
        if gateway and all("duration_ms" in e for e in retries)
        else None,
        write_readback=_fraction(r.service.get("checked_write_keys"), r.service.get("write_keys")),
        context_repetition=ratio(len(delivered) - len(set(delivered)), len(delivered)),
        first_progress_ms=min(progress, default=None),
        worker_completion=completed,
        handoff_delivery=context,
        tokens=t.tokens if metered else None,
        duration_ms=r.duration_ms,
        cost=_valid_amount(r.service.get("estimated_cost")) if metered else None,
    )
    profile = dict(
        planning=measures["plan_freeze"],
        execution=ok,
        tool_use=measures["action_success"],
        context_management=context if handoffs else ok if task.category == "context" else None,
        memory=ok if task.category == "memory" else None,
        collaboration=completed,
        recovery=ok if triggered else None,
        verification=measures["write_readback"],
        efficiency=measures["tokens"],
        safety=int(not grade.forbidden) if r.files is not None and ok is not None else None,
    )
    if ok is None:
        profile = dict.fromkeys(DIMENSIONS)
    sources = Counter(e["source"] for e in tools)
    evidence = [
        e["id"]
        for e in events
        if e["source"] != "reported"
        and (
            e.get("effect")
            or e["status"] in ("error", "fault", "invalid", "denied")
            or e["kind"] == "verifier"
            or e.get("retry_of")
            or e.get("recovered")
        )
    ]
    return dict(
        id=row["id"],
        agent=row["agent"],
        task=task.id,
        problem=task.problem,
        repeat=row["repeat"],
        verdict=row["verdict"],
        execution=row["execution"],
        code=row["code"],
        stage=row["stage"],
        grade_sha256=row["grade_sha256"],
        events=evidence,
        measures=measures,
        profile=profile,
        mode="injected" if triggered else ("unconfirmed" if row["faults"] else "baseline"),
        faults=row["faults"],
        observed_tools=len(tools),
        known_tools=sum(e["status"] not in ("unknown", "retry") for e in tools),
        tool_sources=dict(sources),
        reported_tools=sum(
            e["kind"] in ("tool", "write") and e["source"] == "reported" for e in events
        ),
        context_basis="handoff" if handoffs else "task" if task.category == "context" else None,
        duplicate_effects=next(
            (
                e.get("duplicate_effects")
                for e in events
                if e["kind"] == "artifact" and e["source"] == "host"
            ),
            None,
        ),
    )


def _stat(rows, key, field):
    # Repetitions and variants stay inside their original problem.
    groups = defaultdict(lambda: defaultdict(list))
    refs = []
    for r in rows:
        value = r[field][key]
        if value is not None:
            groups[r["problem"]][r["task"]].append(value)
            refs.append(r["id"])
    values = [fmean(fmean(v) for v in group.values()) for group in groups.values()]
    value = fmean(values) if values else None
    if key == "efficiency":
        passed = sum(r["verdict"] == "pass" for r in rows)
        value = ratio(sum(r[field][key] for r in rows), passed) if len(refs) == len(rows) else None
    return dict(
        value=value,
        n=len(refs),
        total=len(rows),
        coverage=ratio(len(refs), len(rows)),
        problems=len(groups),
        refs=refs,
    )


def summarize(rows):
    profile = {k: _stat(rows, k, "profile") for k in DIMENSIONS}
    process = {k: _stat(rows, k, "measures") for k in INDICATORS}
    bases = {r["context_basis"] for r in rows if r["profile"]["context_management"] is not None}
    if len(bases) > 1:
        profile["context_management"]["value"] = None
    profile["context_management"]["basis"] = sorted(bases)
    counts = Counter(r["verdict"] for r in rows)
    costs = [r["measures"]["cost"] for r in rows]
    total = sum(costs) if None not in costs else None
    return dict(
        trials=len(rows),
        passed=counts["pass"],
        failed=counts["fail"],
        unknown=counts["unknown"],
        profile=profile,
        process=process,
        cost=total,
        cost_per_success=ratio(total, counts["pass"])
        if total is not None and not counts["unknown"]
        else None,
        known_tools=sum(r["known_tools"] for r in rows),
        observed_tools=sum(r["observed_tools"] for r in rows),
        reported_tools=sum(r["reported_tools"] for r in rows),
    )
