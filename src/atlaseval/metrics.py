"""Paired estimates. Repeated samples and variants are not independent problems."""

import random
from collections import Counter, defaultdict
from itertools import combinations
from statistics import fmean, median

from .domain import Experiment, Grade, Verdict


def mean(values):
    items = list(values)
    return fmean(items) if items else None


def paired_interval(deltas: list[float], seed: int):
    if len(deltas) < 2:
        return None
    rng = random.Random(seed)
    draws = sorted(fmean(rng.choices(deltas, k=len(deltas))) for _ in range(1000))
    return [draws[24], draws[974]]


def summarize(exp: Experiment, grades: list[Grade]) -> dict:
    agents = [a.name for a in exp.agents]
    groups = defaultdict(list)
    for t in exp.tasks:
        groups[t.removesuffix("-noise")].append(t)
    by_agent = {name: [] for name in agents}
    valid = defaultdict(list)
    for g in grades:
        s = g.receipt.slot
        by_agent[s.agent].append(g)
        if g.verdict != Verdict.UNKNOWN:
            valid[s.agent, s.task].append(g)
    k = exp.repetitions
    complete = {
        p: ts for p, ts in groups.items() if all(len(valid[a, t]) == k for t in ts for a in agents)
    }
    total = len(exp.tasks) * k
    rows = {}
    scores = {}
    for a, all_rows in by_agent.items():

        def per_problem(fn, agent=a):
            return {p: fmean(fn(valid[agent, t]) for t in ts) for p, ts in complete.items()}

        def rate(batch):
            return fmean(g.verdict == Verdict.PASS for g in batch)

        scores[a] = per_problem(rate)
        successes = sum(g.verdict == Verdict.PASS for g in all_rows)
        failures = sum(g.verdict == Verdict.FAIL for g in all_rows)
        unknown = total - successes - failures
        paired = [g for ts in complete.values() for t in ts for g in valid[a, t]]
        wins = sum(g.verdict == Verdict.PASS for g in paired)
        costs = [g.receipt.telemetry.cost_usd for g in paired]
        tokens = [g.receipt.telemetry.tokens for g in paired]
        rows[a] = dict(
            planned=total,
            recorded=len(all_rows),
            unknown=unknown,
            passed=successes,
            failed=failures,
            bounds=[successes / total, (successes + unknown) / total],
            execution=dict(Counter(g.receipt.execution.value for g in all_rows)),
            pass_at_1=mean(scores[a].values()),
            pass_at_k=mean(per_problem(lambda gs: rate(gs) > 0).values()),
            pass_all_k=mean(per_problem(lambda gs: rate(gs) == 1).values()),
            functional=mean(
                per_problem(lambda gs: fmean(g.functional == Verdict.PASS for g in gs)).values()
            ),
            forbidden=sum(bool(g.forbidden) for g in all_rows),
            median_ms=median(g.receipt.duration_ms for g in paired) if paired else None,
            mean_tokens=mean(tokens) if None not in tokens else None,
            cost_per_success=sum(costs) / wins if wins and None not in costs else None,
            noise_drop=mean(
                rate(valid[a, p]) - rate(valid[a, p + "-noise"])
                for p, ts in complete.items()
                if len(ts) == 2
            ),
        )
    pairs = []
    for a, b in combinations(agents, 2):
        deltas = [scores[a][p] - scores[b][p] for p in complete]
        pairs.append(
            dict(
                left=a,
                right=b,
                delta=mean(deltas),
                ci95=paired_interval(deltas, exp.seed),
                wins=sum(d > 0 for d in deltas),
                ties=deltas.count(0),
                losses=sum(d < 0 for d in deltas),
            )
        )
    return dict(
        repetitions=k,
        complete=list(complete),
        excluded=sorted(set(groups) - set(complete)),
        agents=rows,
        comparisons=pairs,
    )


STAGES = ("requested", "granted", "resolved", "rendered", "sdk_delivered")


def context_summary(data: dict) -> dict:
    """Read AtlasRuntime's safe Observability projection, not private prompts."""
    cases = data.get("cases", [data])
    out = {}
    for c in cases:
        key = c.get("id") or c["run_id"]
        if key in out:
            raise ValueError("duplicate case")
        refs = c["context"]
        counts = {stage: {"yes": 0, "no": 0, "unknown": 0} for stage in STAGES}
        for ref in refs:
            if ref.get("scope") != c["run_id"]:
                raise ValueError("context scope mismatch")
            for stage in STAGES:
                state = ref["stages"].get(stage, {}).get("state", "unknown")
                counts[stage][state] += 1
        verification = c.get("verification") or {}
        out[key] = {
            "mode": c["mode"],
            "references": len(refs),
            "stages": counts,
            "recorded_public": verification.get("public"),
            "recorded_oracle": verification.get("oracle"),
            "recorded_rounds": len(c["rounds"]) if "rounds" in c else None,
            "actions": dict(
                Counter(
                    call.get("status", "unknown") for call in c.get("actions", {}).get("calls", [])
                )
            ),
        }

    return out
