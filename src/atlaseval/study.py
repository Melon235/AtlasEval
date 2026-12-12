"""Offline analysis of predeclared single-factor experiments."""

import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from .adapters.atlas_dag import WRITER_HINT_SHA256, safe_fields
from .domain import Experiment, Grade, Slot, Task
from .engine import plan
from .evidence import category, verified_grade
from .metrics import mean
from .storage import fingerprint, read_json, write_json


def _row(root, slot, task, split, revision):
    trial = root / "trials" / slot.id
    cell = dict(**slot.model_dump(), problem=task["problem"], split=split)
    if not (trial / "grade.json").exists():
        if revision:
            raise ValueError(f"missing original grade for {slot.id}")
        return dict(**cell, verdict="unknown", category="missing", grade_sha256=None)
    g, digest = verified_grade(trial, slot, task)
    if revision:
        other = read_json(revision / "trials" / slot.id / "grade.json")
        if g != Grade.model_validate(other):
            raise ValueError(f"regrade disagrees in {slot.id}")
    r = g.receipt
    t = r.telemetry
    models = [
        e for e in r.trace if e.source == "gateway" and e.kind == "model" and e.status == "ok"
    ]
    return dict(
        **cell,
        grade_sha256=digest,
        verdict=g.verdict.value,
        execution=r.execution.value,
        category=category(g),
        forbidden=len(g.forbidden),
        checks_passed=sum(g.checks.values()),
        checks=len(g.checks),
        duration_ms=r.duration_ms,
        tokens=t.tokens,
        requests=t.requests,
        reasoning_tokens=sum(e.reasoning_tokens for e in models)
        if models and all(e.reasoning_tokens is not None for e in models)
        else None,
        cost=r.service.get("estimated_cost"),
        attempts=t.planner_attempts,
        hint_sent=t.planner_hint_sent,
        writer_read_hint_sent=t.writer_read_hint_sent,
        writer_read_hint_sha256=t.writer_read_hint_sha256,
        writer_target_count=t.writer_target_count,
        first_error=t.first_plan_error,
        first_fields=safe_fields(t.first_plan_error_fields or []),
        last_fields=safe_fields(t.plan_error_fields or []),
        schema_valid=t.plan_schema_valid,
        writer_targets_without_read=t.writer_targets_without_read,
        frozen=bool(t.plan_digest),
        graph_completed=t.plan_execution_ok,
        nodes=t.planned_nodes,
        workers_started=t.workers_started,
        workers_completed=t.workers_completed,
        sealed_changes=t.sealed_changes,
        sandbox_destroyed=t.sandbox_destroyed,
    )


def _total(rows, key):
    values = [r.get(key) for r in rows]
    return sum(values) if None not in values else None


def _arm(agent, rows):
    passed = sum(r["verdict"] == "pass" for r in rows)
    unknown = sum(r["verdict"] == "unknown" for r in rows)
    cost = _total(rows, "cost")
    tokens = _total(rows, "tokens")
    duration = [r["duration_ms"] for r in rows if "duration_ms" in r]
    dag = None
    if agent.mode == "planned_dag":
        retries = [r for r in rows if r.get("attempts") == 2]
        declared = [
            r
            for r in rows
            if r.get("schema_valid") is True
            and (r.get("writer_target_count") or 0) > 0
            and r.get("writer_targets_without_read") is not None
        ]
        missing = sum(r["writer_targets_without_read"] > 0 for r in declared)
        dag = dict(
            observed=sum(r.get("attempts") is not None for r in rows),
            writer_hints=sum(r.get("writer_read_hint_sent") is True for r in rows),
            writer_observed=len(declared),
            writer_missing_read=missing,
            writer_missing_read_rate=missing / len(declared) if declared else None,
            no_write_targets=sum(r.get("writer_target_count") == 0 for r in rows),
            writer_targets_unknown=sum(
                r.get("schema_valid") is True and r.get("writer_target_count") is None for r in rows
            ),
            hints=sum(r.get("hint_sent") is True for r in rows),
            first_errors=dict(Counter(r["first_error"] for r in rows if r.get("first_error"))),
            schema_valid=sum(r.get("schema_valid") is True for r in rows),
            frozen=sum(bool(r.get("frozen")) for r in rows),
            completed=sum(r.get("graph_completed") is True for r in rows),
            retries=len(retries),
            retry_valid=sum(r["schema_valid"] is True for r in retries),
            retry_frozen=sum(r["frozen"] for r in retries),
            retry_passed=sum(r["verdict"] == "pass" for r in retries),
        )
    return dict(
        mode=agent.mode,
        planned=len(rows),
        passed=passed,
        unknown=unknown,
        failed=len(rows) - passed - unknown,
        forbidden=sum(bool(r.get("forbidden")) for r in rows),
        categories=dict(Counter(r["category"] for r in rows)),
        dag=dag,
        with_workers=sum(bool(r.get("workers_started")) for r in rows),
        workers_observed=sum(r.get("workers_started") is not None for r in rows),
        tokens=tokens,
        reasoning_tokens=_total(rows, "reasoning_tokens"),
        cost=cost,
        requests=_total(rows, "requests"),
        median_ms=median(duration) if duration else None,
        cost_per_pass=cost / passed if passed and cost is not None and not unknown else None,
        tokens_per_pass=tokens / passed if passed and tokens is not None and not unknown else None,
    )


def _pairs(rows, baseline, candidate):
    """Compare exactly matched trials, giving each complete problem one vote."""
    lookup = {(r["agent"], r["task"], r["repeat"]): r for r in rows}
    by_problem = defaultdict(list)
    pairs = []
    for b in rows:
        if b["agent"] != baseline:
            continue
        c = lookup[candidate, b["task"], b["repeat"]]
        delta = None
        if "unknown" not in {b["verdict"], c["verdict"]}:
            delta = int(c["verdict"] == "pass") - int(b["verdict"] == "pass")
        by_problem[b["problem"]].append(delta)
        pairs.append(dict(base=b["id"], candidate=c["id"], delta=delta))
    scores = {p: mean(ds) for p, ds in by_problem.items() if None not in ds}
    return dict(
        pairs=pairs,
        excluded=sorted(set(by_problem) - scores.keys()),
        by_problem=scores,
        delta=mean(scores.values()),
        wins=sum(d > 0 for d in scores.values()),
        ties=sum(d == 0 for d in scores.values()),
        losses=sum(d < 0 for d in scores.values()),
        regressions=[p for p in pairs if p["delta"] == -1],
    )


def _exposure(base, agent, factor, groups):
    # Count invocations on the arm that enables the feature, including ablations
    # that turn a baseline feature off. Other adapters have no common signal.
    if agent.mode != "planned_dag" or factor not in {
        "planner_repairs",
        "read_only_hint",
        "writer_read_hint",
    }:
        return None
    enabled = agent if agent.options.get(factor) else base
    rows = [r for r in groups["all"] if r["agent"] == enabled.name]
    if factor == "writer_read_hint":
        both = [r for r in groups["all"] if r["agent"] in (base.name, agent.name)]
        mismatches = [
            r["id"]
            for r in both
            if (r.get("attempts") or 0) < 1
            or r.get("writer_read_hint_sent") is not (r["agent"] == enabled.name)
            or r.get("writer_read_hint_sha256")
            != (WRITER_HINT_SHA256 if r["agent"] == enabled.name else None)
        ]
        return dict(
            arm=enabled.name,
            planned=len(rows),
            observed=sum(r.get("writer_read_hint_sent") is not None for r in rows),
            triggered=[r["id"] for r in rows if r["id"] not in mismatches],
            mismatches=mismatches,
        )
    key, expected = ("attempts", 2) if factor == "planner_repairs" else ("hint_sent", True)
    return {
        "arm": enabled.name,
        "planned": len(rows),
        "observed": sum(r.get(key) is not None for r in rows),
        "triggered": [r["id"] for r in rows if r.get(key) == expected],
    }


def _decision(base, agent, factor, groups, revision):
    contrasts = {k: _pairs(rs, base.name, agent.name) for k, rs in groups.items()}
    overall = contrasts["all"]
    held = contrasts["holdout"]
    cand = [r for r in groups["all"] if r["agent"] == agent.name]
    exposure = _exposure(base, agent, factor, groups)
    # These are triage rules only. A gain can justify another experiment, never deployment.
    if overall["excluded"]:
        state = "incomplete"
    elif any(r["forbidden"] for r in cand):
        state = "write_violation"
    elif exposure and (exposure["observed"] < exposure["planned"] or exposure.get("mismatches")):
        state = "incomplete"
    elif exposure and not exposure["triggered"]:
        state = "not_exercised"
    elif overall["regressions"]:
        state = "regression"
    elif not held["wins"]:
        state = "no_transfer"
    elif held["wins"] < 2:
        state = "limited_transfer"
    else:
        state = "replicate"
    return dict(
        schema="atlaseval.rsi.study.v1",
        baseline=base.name,
        candidate=agent.name,
        factor=factor,
        exposure=exposure,
        state=state,
        auto_apply=False,
        manual_approval=True,
        regrade_verified=revision is not None,
        comparisons=contrasts,
    )


def analyze(root: Path, revision: Path | None = None):
    manifest = read_json(root / "manifest.json")
    exp = Experiment.model_validate(manifest["experiment"])
    spec = exp.study
    if not spec:
        raise ValueError("study must be declared before running")
    tasks = manifest["tasks"]
    if set(tasks) != set(exp.tasks) or any(
        Task.model_validate(t).id != k for k, t in tasks.items()
    ):
        raise ValueError("task identities changed")
    spec.check_split({k: t["problem"] for k, t in tasks.items()})
    matrix = fingerprint([manifest["experiment"], [tasks[k] for k in exp.tasks]])
    slots = [Slot.model_validate(s) for s in manifest["slots"]]
    if matrix != manifest["matrix_digest"] or slots != plan(exp):
        raise ValueError("study matrix or scheduled slots changed")
    if manifest.get("shard", [1, 1]) != [1, 1]:
        raise ValueError("combine shards before analyzing a study")
    digest = fingerprint(manifest)
    if revision:
        rev = read_json(revision / "revision.json")
        if rev["manifest_digest"] != digest or rev["verifier"] != exp.verifier:
            raise ValueError("regrade does not match run or verifier")
    rows = [
        _row(
            root,
            s,
            tasks[s.task],
            "holdout" if s.task in spec.holdout_tasks else "development",
            revision,
        )
        for s in slots
    ]
    agents = {a.name: a for a in exp.agents}
    base = agents[spec.baseline]
    groups = {
        "all": rows,
        "development": [r for r in rows if r["split"] == "development"],
        "holdout": [r for r in rows if r["split"] == "holdout"],
    }
    evidence = fingerprint([digest, [[r["id"], r["grade_sha256"]] for r in rows]])
    decisions = []
    for name in spec.candidates:
        candidate = agents[name]
        item = _decision(base, candidate, spec.factor(base, candidate), groups, revision)
        decisions.append(dict(**item, evidence_sha256=evidence))
    return dict(
        schema="atlaseval.study.v1",
        experiment=exp.name,
        manifest_sha256=digest,
        evidence_sha256=evidence,
        model=exp.model,
        thinking=exp.gateway.thinking if exp.gateway else None,
        effort=exp.gateway.reasoning_effort if exp.gateway else None,
        currency=exp.gateway.currency if exp.gateway else None,
        repetitions=exp.repetitions,
        baseline=base.name,
        regrade_verified=revision is not None,
        splits={
            k: {a.name: _arm(a, [r for r in rs if r["agent"] == a.name]) for a in exp.agents}
            for k, rs in groups.items()
        },
        trials=rows,
        decisions=decisions,
    )


def publish(root: Path, revision: Path | None = None) -> Path:
    from .study_report import html, markdown

    result = analyze(root, revision)
    dest = (revision or root) / "study"
    write_json(dest / "summary.json", result)
    (dest / "decisions.jsonl").write_text(
        "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in result["decisions"]),
        encoding="utf8",
    )
    (dest / "report.md").write_text(markdown(result), encoding="utf8")
    (dest / "report.html").write_text(html(result), encoding="utf8")
    return dest
