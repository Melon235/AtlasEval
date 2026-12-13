"""Statistics are computed at problem level, never by treating repetitions as IID."""

from collections import Counter, defaultdict
from dataclasses import asdict
from math import comb
from statistics import fmean

from ..metrics import mean, paired_interval
from ..storage import fingerprint
from .inputs import Batch

EPS = 1e-12
SEED = 235


def sign_test(wins: int, losses: int) -> float | None:
    """Two-sided conditional binomial test on non-tied independent problems."""
    n = wins + losses
    if not n:
        return None
    if abs(wins - losses) <= 1:
        return 1.0
    term = total = 1
    for i in range(min(wins, losses)):
        term = term * (n - i) // (i + 1)
        total += term
    return min(1.0, 2 * total / (1 << n))


def _holm(pairs):
    # Untestable planned contrasts stay in the family (conservatively p=1).
    valid = sorted((p["p_sign"], i) for i, p in enumerate(pairs) if p["p_sign"] is not None)
    adjusted = 0
    for rank, (value, index) in enumerate(valid):
        adjusted = max(adjusted, min(1.0, (len(pairs) - rank) * value))
        pairs[index]["p_holm"] = adjusted
        pairs[index]["significant"] = adjusted <= 0.05


def _tasks(batch: Batch, agent: str):
    if agent not in batch.agents:
        raise ValueError(f"unknown agent: {agent}")
    groups = defaultdict(list)
    for r in batch.trials:
        if r.agent == agent:
            groups[r.task].append(r)
    if groups.keys() != batch.tasks.keys():
        raise ValueError("missing or unexpected task")
    results = {}
    for name, items in sorted(groups.items()):
        rows = sorted(items, key=lambda r: r.repeat)
        n = batch.source["samples"]
        if [r.repeat for r in rows] != list(range(1, n + 1)):
            raise ValueError("expected each repeat exactly once")
        values = sorted(r.score for r in rows if r.score is not None)
        full = len(values) == n
        # Mean absolute gap over all unordered pairs, computed on sorted scores.
        gap = (
            sum((2 * i - n + 1) * v for i, v in enumerate(values)) / comb(n, 2)
            if full and n > 1
            else None
        )
        results[name] = {
            "refs": [r.id for r in rows],
            "scored": len(values),
            "planned": n,
            "missing": dict(Counter(r.reason for r in rows if r.score is None)),
            "mean": fmean(values) if full else None,
            "gap": max(0.0, gap) if gap is not None else None,
            "variable": values[-1] - values[0] > EPS if gap is not None else None,
            "any_full": values[-1] >= 1 - 1e-6 if full else None,
            "all_full": values[0] >= 1 - 1e-6 if full else None,
        }
    return results


def _strata(tasks):
    groups = defaultdict(list)
    for key, task in sorted(tasks.items()):
        groups["all", "all"].append(key)
        for axis in ("difficulty", "capability", "split"):
            if axis != "split" or task[axis] != "all":
                groups[axis, task[axis]].append(key)
    return groups


def _arm(keys, cells):
    total = sum(cells[k]["planned"] for k in keys)
    scored = sum(cells[k]["scored"] for k in keys)
    valid = [cells[k] for k in keys if cells[k]["mean"] is not None]
    repeated = [r for r in valid if r["gap"] is not None]
    return dict(
        planned=total,
        scored=scored,
        coverage=scored / total,
        complete_tasks=len(valid),
        repeated_tasks=len(repeated),
        variable_tasks=sum(r["variable"] for r in repeated),
        variable_rate=mean(r["variable"] for r in repeated),
        repeat_gap=mean(r["gap"] for r in repeated),
        any_full_rate=mean(r["any_full"] for r in valid),
        all_full_rate=mean(r["all_full"] for r in valid),
    )


def _difference(x, y):
    return y - x if x is not None and y is not None else None


def _stratum(tasks, keys, left, right):
    grouped = defaultdict(list)
    for key in keys:
        grouped[tasks[key]["problem"]].append(key)
    problems = {}
    for problem, names in grouped.items():

        def score(arm, selected=names):
            scores = [arm[k]["mean"] for k in selected]
            return fmean(scores) if None not in scores else None

        x, y = score(left), score(right)
        problems[problem] = dict(tasks=names, baseline=x, candidate=y, delta=_difference(x, y))
    valid = [v for v in problems.values() if v["delta"] is not None]
    stats = dict(
        tasks=len(keys),
        problems=len(grouped),
        paired=len(valid),
        baseline={**_arm(keys, left), "score": mean(r["baseline"] for r in valid)},
        candidate={**_arm(keys, right), "score": mean(r["candidate"] for r in valid)},
        delta=mean(r["delta"] for r in valid),
    )
    return stats, problems


def _dependence(tasks):
    duplicates = set()
    for key in ("cluster", "input_sha256"):
        memberships = defaultdict(set)
        for row in tasks.values():
            memberships[row[key]].add(row["problem"])
        duplicates.update(tuple(sorted(g)) for g in memberships.values() if len(g) > 1)
    return [list(group) for group in sorted(duplicates)]


def _pair(a, b, name, other, left, shared):
    baseline, candidate = a.agents[name], b.agents[other]
    if (
        baseline["receipt_sha256"] == candidate["receipt_sha256"]
        or baseline["conditions_sha256"] != candidate["conditions_sha256"]
    ):
        raise ValueError("same receipt or different agent limits, faults or native conditions")
    x, y = baseline.get("models_sha256"), candidate.get("models_sha256")
    if x and y and x != y:
        raise ValueError("returned models differ")
    right = _tasks(b, other)
    rows = {}
    for key, task in sorted(a.tasks.items()):
        rows[key] = dict(
            **{k: task[k] for k in ("problem", "difficulty", "capability", "split")},
            baseline=left[key],
            candidate=right[key],
            delta=_difference(left[key]["mean"], right[key]["mean"]),
        )
    strata = []
    for (axis, label), keys in _strata(a.tasks).items():
        stats, group = _stratum(a.tasks, keys, left, right)
        if axis == "all":
            overall, problems = stats, group
        else:
            strata.append(dict(axis=axis, label=label, **stats))
    ds = [p["delta"] for p in problems.values() if p["delta"] is not None]
    wins = sum(d > EPS for d in ds)
    losses = sum(d < -EPS for d in ds)
    excluded = [k for k, p in problems.items() if p["delta"] is None]
    reasons = []
    if excluded:
        reasons.append("incomplete")
    if shared:
        reasons.append("shared_inputs_or_templates")
    if len(ds) < 5:
        reasons.append("few_problems")
    if a.source["samples"] < 2:
        reasons.append("single_sample")
    if baseline["conditions_sha256"] is None:
        reasons.append("unverified_conditions")
    if (
        a.source["model"]
        and not a.source["simulated"]
        and not (x == y == fingerprint([a.source["model"]]))
    ):
        reasons.append("unverified_model")
    ci = paired_interval(ds, SEED) if not reasons and max(ds) - min(ds) > EPS else None
    return dict(
        baseline=name,
        candidate=other,
        baseline_identity=baseline,
        candidate_identity=candidate,
        overall=overall,
        strata=strata,
        tasks=rows,
        problems=problems,
        wins=wins,
        ties=len(ds) - wins - losses,
        losses=losses,
        excluded=excluded,
        regressions=[k for k, r in rows.items() if r["delta"] is not None and r["delta"] < -EPS],
        gains=[k for k, r in rows.items() if r["delta"] is not None and r["delta"] > EPS],
        inference_blocked=reasons,
        ci95=ci,
        constant_delta=bool(ds and max(ds) - min(ds) <= EPS),
        p_sign=sign_test(wins, losses) if not reasons else None,
        p_holm=None,
        significant=None,
    )


def compare(a: Batch, baseline=None, candidates=None, against: Batch | None = None):
    b = against or a
    for key in ("suite", "kind", "metric", "samples", "selection_sha256", "controls_sha256"):
        if a.source[key] != b.source[key]:
            raise ValueError(f"different comparison conditions: {key}")
    baseline = baseline or a.baseline or next(iter(a.agents))
    left = _tasks(a, baseline)
    if not candidates:
        if not against and a.baseline == baseline and a.candidates:
            candidates = a.candidates
        else:
            candidates = [n for n in b.agents if against or n != baseline]
    if not candidates or len(set(candidates)) != len(candidates):
        raise ValueError("provide one or more unique candidate agents")
    shared = _dependence(a.tasks)
    pairs = [_pair(a, b, baseline, c, left, shared) for c in candidates]
    _holm(pairs)
    rows = [
        {**asdict(r), "side": side, "trial": r.id, "id": f"{side}/{r.id}"}
        for side, batch, names in [("baseline", a, {baseline}), ("candidate", b, set(candidates))]
        for r in batch.trials
        if r.agent in names
    ]
    summary = dict(
        schema="atlaseval.reliability.v1",
        baseline_source=a.source,
        candidate_source=b.source,
        evidence_sha256=fingerprint([a.source, b.source, rows]),
        complete=not any(p["excluded"] for p in pairs),
        has_regression=any(p["regressions"] for p in pairs),
        shared_problems=shared,
        comparisons=pairs,
        auto_apply=False,
        method=dict(
            unit="problem",
            bootstrap_seed=SEED,
            bootstrap_draws=1000,
            test="two_sided_exact_sign",
            correction="holm",
            family=len(pairs),
            alpha=0.05,
        ),
    )
    return summary, rows
