"""Diagnostics are evidence labels, not causal claims."""

import math
from collections import Counter, defaultdict
from itertools import pairwise
from statistics import fmean

from .domain import Task, Verdict
from .trace import analyze


def aggregate(exp, manifest, grades, summary):
    data = defaultdict(list)
    tasks = {k: Task.model_validate(t) for k, t in manifest["tasks"].items()}
    for g in grades:
        slot = g.receipt.slot
        data[slot.agent].append(g)
    curves = defaultdict(list)
    for a in exp.agents:
        row = summary["agents"][a.name]
        labels = Counter()
        indicators = defaultdict(list)
        by_suite = defaultdict(Counter)
        paired = []
        for g in data[a.name]:
            task = tasks[g.receipt.slot.task]
            diag = analyze(g, task, exp.gateway.context_window if exp.gateway else None)
            labels.update(diag["categories"])
            by_suite[task.category][g.verdict.value] += 1
            if g.receipt.slot.task.removesuffix("-noise") in summary["complete"]:
                paired.append(g)
                for field, value in diag["indicators"].items():
                    if value is not None:
                        indicators[field].append(value)
        wins = sum(g.verdict == Verdict.PASS for g in paired)
        costs = [
            g.receipt.service.get("estimated_cost", g.receipt.telemetry.cost_usd) for g in paired
        ]
        times = sorted(g.receipt.duration_ms for g in paired)
        row.update(
            diagnostics=dict(labels),
            suites={k: dict(v) for k, v in by_suite.items()},
            behavior={k: {"mean": fmean(v), "n": len(v)} for k, v in indicators.items()},
            p95_ms=times[math.ceil(0.95 * len(times)) - 1] if times else None,
            tokens_per_success=row["mean_tokens"] * len(paired) / wins
            if row["mean_tokens"] is not None and wins
            else None,
            estimated_per_success=sum(costs) / wins if wins and None not in costs else None,
            currency=exp.gateway.currency if exp.gateway else "USD",
            budget_tokens=a.limits.tokens,
            paired_n=len(paired),
        )
        if a.limits.tokens and row["pass_at_1"] is not None:
            curves[a.series or a.name].append((a.limits.tokens, row["pass_at_1"]))
    if exp.gateway:
        known = [g.receipt.service.get("estimated_cost") for g in grades]
        costs = [v for v in known if v is not None]
        summary["budget"] = {
            "currency": exp.gateway.currency,
            "known_cost": round(sum(costs), 10),
            "unpriced": len(manifest["slots"]) - len(costs),
            "limit": exp.gateway.run_cost,
            "simulation": exp.gateway.provider == "offline",
        }
        # A previous incomplete charge may have been reconciled at campaign level.
        # Ranking individual agents by final-row cost would hide the earlier attempts.
        if manifest.get("recovery"):
            for row in summary["agents"].values():
                row["estimated_per_success"] = row["cost_per_success"] = None
    summary["curves"] = {}
    for name, points in curves.items():
        points.sort()
        if len(points) < 2 or len(set(x for x, _ in points)) != len(points):
            continue
        area = sum((x2 - x1) * (y1 + y2) / 2 for (x1, y1), (x2, y2) in pairwise(points))
        summary["curves"][name] = {
            "points": points,
            "normalized_auc": area / (points[-1][0] - points[0][0]),
        }
    # Cost frontier excludes unavailable costs, zero successes and incomplete pairs.
    valid = {
        k: (v["estimated_per_success"], v["pass_at_1"])
        for k, v in summary["agents"].items()
        if v["estimated_per_success"] is not None
    }
    summary["pareto"] = [
        k
        for k, (cost, success) in valid.items()
        if not any(
            c <= cost and s >= success and (c < cost or s > success) for c, s in valid.values()
        )
    ]
    return summary
