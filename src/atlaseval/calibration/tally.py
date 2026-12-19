"""Two original reviewers, then a third reviewer only for immutable disagreements."""

from collections import Counter
from math import sqrt

from ..storage import fingerprint
from .ballots import Answer
from .common import TARGETS, ratio

BINARY = {"pass", "fail"}


def _wilson(n, d):
    if not d:
        return None
    p = n / d
    z = 1.959963984540054
    center = p + z * z / (2 * d)
    half = z * sqrt(p * (1 - p) / d + z * z / (4 * d * d))
    return [max(0, (center - half) / (1 + z * z / d)), min(1, (center + half) / (1 + z * z / d))]


def agreement(pairs, *, model=False):
    """Binary comparisons only. Preserve opportunities, abstentions and missing evidence."""
    scored = Counter((left, right) for left, right in pairs if left in BINARY and right in BINARY)
    n = sum(scored.values())
    tp, tn, fp, fn = (
        scored[a, b]
        for a, b in [("pass", "pass"), ("fail", "fail"), ("fail", "pass"), ("pass", "fail")]
    )
    expected = (tp + fn) * (tp + fp) + (tn + fp) * (tn + fn)
    base = sum(left in BINARY for left, _ in pairs) if model else len(pairs)
    stats = dict(
        eligible=base,
        compared=n,
        coverage=ratio(n, base),
        agreement=ratio(tp + tn, n),
        kappa=ratio(n * (tp + tn) - expected, n * n - expected),
        matrix=dict(pass_pass=tp, fail_fail=tn, fail_pass=fp, pass_fail=fn),
    )
    if model:
        stats.update(
            false_accept_rate=ratio(fp, tn + fp),
            negative_denominator=tn + fp,
            false_reject_rate=ratio(fn, tp + fn),
            positive_denominator=tp + fn,
            false_accept_wilson95=_wilson(fp, tn + fp),
            false_reject_wilson95=_wilson(fn, tp + fn),
            unknown_predictions=sum(left in BINARY and right == "unknown" for left, right in pairs),
            absent_predictions=sum(left in BINARY and right is None for left, right in pairs),
            abstained_predictions=sum(
                left in BINARY and right == "abstain" for left, right in pairs
            ),
        )
    return stats


def _decision(first, second, arbiter):
    if first is None or second is None:
        return "pending", None
    if "abstain" in (first, second):
        return "abstained", None
    if first == second:
        return ("consensus", first) if first in BINARY else ("insufficient", None)
    if arbiter in BINARY:
        return "adjudicated", arbiter
    if arbiter == "unknown":
        return "insufficient", None
    return "disputed", None


def _verdict(vote):
    return vote.verdict if vote else None


def disagreements(data, target, votes):
    cases = {}
    for c in data.cases:
        pair = [votes.get((c.id, target, role)) for role in ("first", "second")]
        if _decision(*map(_verdict, pair), None)[0] == "disputed":
            cases[c.id] = fingerprint([v.model_dump() for v in pair])
    return cases


def _ref(v: Answer):
    # Free text stays in its signed file. Keep a stable join for later inspection.
    return dict(
        id=v.id, verdict=v.verdict, evidence=v.evidence, answer_sha256=fingerprint(v.model_dump())
    )


def _summarize(rows, has_model):
    totals = Counter(right["status"] for right in rows)
    return dict(
        cases=len(rows),
        status=dict(totals),
        confirmed=sum(right["reference"] in BINARY for right in rows),
        disagreements=sum(right["disagreement"] for right in rows),
        arbitration_received=sum(right["arbiter"] is not None for right in rows),
        inter_rater=agreement([(right["first"], right["second"]) for right in rows]),
        model=agreement([(right["reference"], right["model"]) for right in rows], model=True)
        if has_model
        else None,
    )


def tally(data, votes, model_targets):
    rows = []
    summary = {}
    for target in TARGETS:
        group = []
        for c in data.cases:
            key = (c.id, target)
            cast = {
                role: votes.get((*key, role)) for role in ("first", "second", "arbiter", "model")
            }
            labels = {k: _verdict(v) for k, v in cast.items()}
            first, second, arbiter = labels["first"], labels["second"], labels["arbiter"]
            conflict = _decision(first, second, None)[0] == "disputed"
            if arbiter is not None and not conflict:
                raise ValueError("arbiter cannot replace an original consensus or missing vote")
            status, ref = _decision(first, second, arbiter)
            group.append(
                dict(
                    case=c.id,
                    target=target,
                    family=c.family,
                    **labels,
                    status=status,
                    disagreement=conflict,
                    reference=ref,
                    refs={k: _ref(v) for k, v in cast.items() if v},
                )
            )
        by = {}
        for row in group:
            by.setdefault(row["family"], []).append(row)
        has_model = target in model_targets
        summary[target] = dict(
            **_summarize(group, has_model),
            by_family={k: _summarize(v, has_model) for k, v in sorted(by.items())},
        )
        rows.extend(group)
    # Two dimensions per case-review: a partial form cannot count as a completed review.
    paired = sum(
        all((c.id, t, role) in votes for t in TARGETS)
        for c in data.cases
        for role in ("first", "second")
    )
    initial = sum(role in ("first", "second") for _, _, role in votes)
    return dict(
        planned_reviews=2 * len(data.cases),
        completed_reviews=paired,
        primary_decisions=initial,
        targets=summary,
    ), rows
