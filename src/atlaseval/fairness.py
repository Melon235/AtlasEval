"""Pair-local checks. Report available evidence without certifying equivalence."""

from collections import defaultdict
from itertools import combinations
from statistics import fmean

from .atlasbench import CATALOG
from .metrics import paired_interval

CHECKS = {
    "model": "返回模型",
    "budget": "预算上限",
    "environment": "执行环境",
    "permissions": "工具与权限",
    "interventions": "故障计划",
    "exposure": "实际触发",
    "telemetry": "工具证据",
    "independence": "问题独立性",
    "sample": "样本与重复",
    "integrity": "封存校验",
}
LABELS = {
    "aligned": "记录一致",
    "different": "存在差异",
    "unknown": "证据不足",
    "limited": "受限",
    "na": "不适用",
    "blocked": "不可直接比较",
    "descriptive": "仅作描述",
    "paired": "可做配对分析",
}


def template(task):
    family = CATALOG.get(task.id, (None,))[0]
    if family in {"tools", "reliability"}:
        return ("atlasbench", "protocol")
    if family and family != "coding":
        return ("atlasbench", family)
    return ("problem", task.problem)


def _equality(left, right):
    return "aligned" if left == right else "different"


def _signals(agent, rows, receipts):
    models = set()
    profiles = set()
    sandboxes = set()
    full_models = full_profiles = True
    for row in rows:
        r = receipts[row["id"]]
        returned = r.telemetry.returned_models
        if returned:
            models.update(returned)
        elif not any(f["target"] == "model" and f["state"] == "triggered" for f in row["faults"]):
            full_models = False
        hashes = r.service.get("request_profiles_sha256")
        if isinstance(hashes, list) and hashes and all(isinstance(h, str) for h in hashes):
            profiles.update(hashes)
        else:
            full_profiles = False
        if agent.backend == "atlas" and r.telemetry.sandbox_provider:
            sandboxes.add(r.telemetry.sandbox_provider)
    return dict(
        models=models,
        profiles=profiles,
        sandboxes=sandboxes,
        full_models=full_models,
        full_profiles=full_profiles,
    )


def _checks(left, right, signals_a, signals_b, pairs, exp, sealed, shared, excluded, n):
    a, b = signals_a, signals_b
    if not exp.gateway:
        model = "na" if left.backend == right.backend == "fixture" else "unknown"
    elif (
        a["models"]
        and b["models"]
        and (a["models"] != b["models"] or len(a["models"] | b["models"]) > 1)
    ):
        model = "different"
    elif not (a["full_models"] and b["full_models"] and a["models"] and b["models"]):
        model = "unknown"
    elif {exp.model} != a["models"]:
        model = "limited"
    else:
        model = "aligned"
    if left.backend != right.backend or a["sandboxes"] != b["sandboxes"]:
        env = "different"
    elif left.backend in ("lab", "fixture"):
        env = "aligned"
    else:
        # No reliable host CPU, memory, dependency or network parity proof.
        env = "unknown"
    if (
        left.backend != right.backend
        or left.mode != right.mode
        or (
            left.backend == "lab"
            and left.options.get("handoffs", False) != right.options.get("handoffs", False)
        )
    ):
        grants = "different"
    elif left.backend in ("lab", "fixture"):
        grants = "aligned"
    elif a["full_profiles"] and b["full_profiles"] and a["profiles"] != b["profiles"]:
        grants = "different"
    else:
        grants = "unknown"  # Tool schemas cannot prove equal effective grants.

    def rules(r):
        return sorted((f["target"], f["effect"], f["at"]) for f in r["faults"])

    declared = {(f.target, f.effect, f.at) for f in left.faults} == {
        (f.target, f.effect, f.at) for f in right.faults
    } and all(rules(x) == rules(y) for x, y in pairs)

    def observed(r):
        return sorted((f["target"], f["effect"], f["at"], f["state"]) for f in r["faults"])

    if any(f["state"] == "unknown" for pair in pairs for r in pair for f in r["faults"]):
        exposure = "unknown"
    elif not any(r["faults"] for pair in pairs for r in pair):
        exposure = "na"
    else:
        exposure = _equality([observed(x) for x, y in pairs], [observed(y) for x, y in pairs])

    def sources(r):
        return set(r["tool_sources"])

    if not any(r["observed_tools"] or r["reported_tools"] for pair in pairs for r in pair):
        telemetry = "na" if left.backend == right.backend == "fixture" else "unknown"
    elif any(
        r["reported_tools"] or r["observed_tools"] != r["known_tools"]
        for pair in pairs
        for r in pair
    ):
        telemetry = "limited"
    elif any(sources(x) != sources(y) for x, y in pairs):
        telemetry = "different"
    else:
        telemetry = "aligned"
    limits = _equality(left.limits, right.limits)
    if limits == "aligned" and exp.gateway and exp.gateway.run_cost:
        limits = "limited"  # Earlier slots may consume a shared run cap.
    return dict(
        model=model,
        budget=limits,
        environment=env,
        permissions=grants,
        interventions="aligned" if declared else "different",
        exposure=exposure,
        telemetry=telemetry,
        independence="limited" if shared else "aligned",
        sample="limited" if excluded or n < 5 or exp.repetitions < 2 else "aligned",
        integrity="aligned" if sealed else "unknown",
    )


def _compare(left, right, rows, signals, exp, sealed, shared):
    a, b = left.name, right.name
    lookup = {(r["task"], r["repeat"]): r for r in rows[b]}
    pairs = [(r, lookup[r["task"], r["repeat"]]) for r in rows[a]]
    scores = defaultdict(list)
    regressions = []
    gains = []
    for x, y in pairs:
        problem = x["problem"]
        delta = None
        if "unknown" not in (x["verdict"], y["verdict"]):
            delta = int(y["verdict"] == "pass") - int(x["verdict"] == "pass")
            if delta:
                (gains if delta > 0 else regressions).append([x["id"], y["id"]])
        scores[problem].append(delta)
    valid = {k: fmean(ds) for k, ds in scores.items() if None not in ds}
    excluded = sorted(set(scores) - set(valid))
    checks = _checks(
        left, right, signals[a], signals[b], pairs, exp, sealed, shared, excluded, len(valid)
    )
    status = "paired"
    if not valid or any(checks[k] == "different" for k in ("model", "budget", "interventions")):
        status = "blocked"
    elif any(v not in ("aligned", "na") for v in checks.values()):
        status = "descriptive"
    ds = list(valid.values())
    declared = bool(exp.study and exp.study.baseline == a and b in exp.study.candidates)
    return dict(
        left=a,
        right=b,
        declared=declared,
        checks=checks,
        status=status,
        problems=len(valid),
        excluded=excluded,
        by_problem=valid,
        delta=fmean(ds) if ds else None,
        ci95=paired_interval(ds, exp.seed) if not shared and status != "blocked" else None,
        wins=sum(d > 0 for d in ds),
        ties=ds.count(0),
        losses=sum(d < 0 for d in ds),
        regressions=regressions,
        gains=gains,
        tools_comparable=checks["telemetry"] == "aligned"
        and status != "blocked"
        and all(x["observed_tools"] and y["observed_tools"] for x, y in pairs),
    )


def audit(exp, tasks, records, grouped, sealed):
    receipts = {r["id"]: g.receipt for g, r in records}
    signals = {a.name: _signals(a, grouped[a.name], receipts) for a in exp.agents}
    by_template = defaultdict(set)
    by_input = defaultdict(set)
    for task in tasks.values():
        by_template[template(task)].add(task.problem)
        by_input[task.input_digest].add(task.problem)
    shared = [sorted(v) for v in by_template.values() if len(v) > 1]
    duplicates = [sorted(v) for v in by_input.values() if len(v) > 1]
    agents = list(exp.agents)
    if exp.study:
        agents.sort(key=lambda a: a.name != exp.study.baseline)
    pairs = [
        _compare(a, b, grouped, signals, exp, sealed, bool(shared or duplicates))
        for a, b in combinations(agents, 2)
    ]
    gateway = exp.gateway
    controls = {
        a.name: dict(
            limits=a.limits.model_dump(),
            returned_models=len(signals[a.name]["models"]),
            request_profiles=len(signals[a.name]["profiles"]),
            backend=a.backend
            if a.backend in ("fixture", "lab", "command", "http", "chat", "harbor", "atlas")
            else "plugin",
            mode=a.mode if a.backend == "atlas" else None,
        )
        for a in exp.agents
    }
    return dict(
        problems=len({t.problem for t in tasks.values()}),
        tasks=len(tasks),
        shared_templates=shared,
        duplicate_inputs=duplicates,
        repetitions=exp.repetitions,
        timeout_seconds=exp.timeout_seconds,
        controls=controls,
        shared_cap=gateway.run_cost if gateway else None,
        thinking=gateway.thinking if gateway else None,
        effort=gateway.reasoning_effort if gateway else None,
        temperature=gateway.temperature if gateway else None,
        pairs=pairs,
    )
