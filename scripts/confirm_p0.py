"""Offline, stricter confirmation for the predeclared P0 protocol. No model or execution port."""

import argparse
from collections import Counter
from pathlib import Path

import yaml

from atlaseval.adapters.atlas_dag import READ_ONLY_HINT, WRITER_HINT_SHA256
from atlaseval.domain import Experiment, Receipt
from atlaseval.grading import IMAGE
from atlaseval.metrics import paired_interval
from atlaseval.storage import fingerprint, read_json, sha, write_json
from atlaseval.study import analyze

REPO = Path(__file__).resolve().parents[1]
SPEC = REPO / "docs/p0-study.yaml"
MATRIX = REPO / "configs/p0.yaml"
# Original study registration, commit 7860cf4. The first launch record
# predates the explicit protocol hash field.
REGISTERED_P0 = "3bde5c60485bb39b81238ceb7800cf8f649841fcdc2e373b9e30297813711215"


def validate_protocol(manifest, spec, lock):
    """Check the frozen schedule and controls before looking at the effect."""
    exp = Experiment.model_validate(manifest["experiment"])
    tasks = spec["tasks"]
    groups = tasks["holdout"]
    held = [t for g in groups.values() for t in g]
    compare = spec["comparison"]
    schedule = spec["schedule"]
    fixed = spec["controls"]
    gateway = exp.gateway
    if (
        spec["schema"] != "atlaseval.p0.design.v1"
        or fingerprint(spec) != REGISTERED_P0
        or lock.get("protocol_sha256", REGISTERED_P0) != REGISTERED_P0
        or not exp.study
        or not gateway
        or exp != Experiment.model_validate(yaml.safe_load(MATRIX.read_text()))
        or exp.tasks != tasks["development"] + held
        or len({t["problem"] for t in manifest["tasks"].values()}) != len(exp.tasks)
        or exp.study.holdout_tasks != held
        or exp.study.baseline != compare["baseline"]
        or exp.study.candidates != [compare["candidate"]]
        or {a.name: dict(mode=a.mode, options=a.options) for a in exp.agents} != spec["arms"]
        or sha(compare["planner_suffix"].encode()) != WRITER_HINT_SHA256
        or any(getattr(exp, k) != schedule[k] for k in ("jobs", "seed", "repetitions"))
        or len(manifest["slots"]) != schedule["expected_trials"]
        or len(held) * exp.repetitions != schedule["expected_holdout_pairs"]
        or manifest["verifier_image"] != IMAGE
        or gateway.run_cost != fixed["proposed_run_limit_cny"]
        or manifest["provider_url_digest"] != fingerprint("https://api.deepseek.com")
        or lock["matrix_digest"] != manifest["matrix_digest"]
        or lock["atlas_commit"] != spec["revisions"]["runtime"]
        or lock["readonly_sha256"] != sha(READ_ONLY_HINT.encode())
        or lock["writer_sha256"] != WRITER_HINT_SHA256
        or lock["run_limit_cny"] != gateway.run_cost
        or lock["config_sha256"] != sha(MATRIX.read_bytes())
    ):
        raise ValueError("run does not match the P0 protocol or launch record")
    for name, ids in groups.items():
        for tid in ids:
            task = manifest["tasks"][tid]
            if task["category"] != name or len(task["allowed"]) != (2 if name == "edit_two" else 1):
                raise ValueError("task layout differs from the declared split")
    return exp


def metering(root, exp, rows):
    """Independently reconcile per-call usage, per-trial costs and the run ledger."""
    cfg = exp.gateway
    budget = read_json(root / "budget.json")
    counts = Counter()
    issues = []
    amount = 0.0
    for row in rows:
        key = row["id"]
        r = Receipt.model_validate(read_json(root / "trials" / key / "receipt.json"))
        t = r.telemetry
        service = r.service
        if r.note in {"limit: run_cost", "run_cost"}:
            issues.append([key, "campaign_limit"])
        if t.model != exp.model or t.returned_models != [exp.model]:
            issues.append([key, "model"])
        if t.sandbox_provider:
            if (
                t.sandbox_provider != "opensandbox"
                or t.sandbox_host_separation is not True
                or t.sandbox_destroyed is not True
                or t.sandbox_network_probe != "PASS"
            ):
                issues.append([key, "sandbox"])
            else:
                counts["sandbox_verified"] += 1
        elif row["agent"] == "direct" or t.plan_digest:
            issues.append([key, "sandbox_missing"])
        else:
            counts["no_frozen_graph"] += 1
        calls = [
            s for s in r.trace if s.source == "gateway" and s.kind == "model" and s.status == "ok"
        ]
        counts["calls"] += len(calls)
        counts["reasoning_trials"] += int(any(s.reasoning_observed for s in calls))
        counts["reasoning_calls"] += sum(bool(s.reasoning_observed) for s in calls)
        if not calls or any(
            s.sent is None or s.received is None or s.http_status != 200 for s in calls
        ):
            issues.append([key, "usage_evidence"])
            continue
        input_tokens = sum(s.sent for s in calls)
        output_tokens = sum(s.received for s in calls)
        hits = sum(s.cached or 0 for s in calls)
        counts["input"] += input_tokens
        counts["output"] += output_tokens
        counts["cached_input"] += hits
        counts["reasoning"] += sum(s.reasoning_tokens or 0 for s in calls)
        counts["missing_reasoning_usage"] += sum(s.reasoning_tokens is None for s in calls)
        cost = (
            (input_tokens - hits) * cfg.input_per_million
            + hits * cfg.cached_per_million
            + output_tokens * cfg.output_per_million
        ) / 1_000_000
        amount += cost
        if (
            service.get("currency") != cfg.currency
            or service.get("usage_complete") is not True
            or abs(service.get("reserved_unsettled", 1)) > 1e-9
            or service.get("estimated_cost") is None
            or abs(service["estimated_cost"] - cost) > 1e-8
            or t.tokens != input_tokens + output_tokens
            or t.requests != len(calls)
        ):
            issues.append([key, "trial_ledger"])
    if (
        budget["uncertain"]
        or abs(budget["unsettled"]) > 1e-9
        or budget["limit"] != cfg.run_cost
        or budget["currency"] != cfg.currency
        or abs(amount - budget["spent_estimate"]) > 1e-8
        or amount > cfg.run_cost
    ):
        issues.append(["run", "campaign_ledger"])
    return dict(
        **counts,
        estimated_cny=round(budget["spent_estimate"], 8),
        recalculated_cny=round(amount, 8),
        issues=issues,
    )


def breakdown(rows, holdout, baseline, candidate):
    """Compute descriptive strata. Count only declared, valid writers for read gaps."""
    result = {}
    for name, ids in holdout.items():
        agents = {}
        for subject in ("direct", baseline, candidate):
            group = [r for r in rows if r["agent"] == subject and r["task"] in ids]
            declared = [
                r
                for r in group
                if r.get("schema_valid")
                and (r.get("writer_target_count") or 0) > 0
                and r.get("writer_targets_without_read") is not None
            ]
            agents[subject] = dict(
                n=len(group),
                passed=sum(r["verdict"] == "pass" for r in group),
                unknown=sum(r["verdict"] == "unknown" for r in group),
                frozen=sum(bool(r.get("frozen")) for r in group) if subject != "direct" else None,
                writers=len(declared) if subject != "direct" else None,
                missing=sum(r["writer_targets_without_read"] > 0 for r in declared)
                if subject != "direct"
                else None,
                blocked=sum(r["category"] == "plan_graph_path_denied" for r in group)
                if subject != "direct"
                else None,
            )
        result[name] = agents
    return result


def assess(summary, spec, audit):
    policy = spec["decision"]
    (action,) = summary["decisions"]
    base, candidate = action["baseline"], action["candidate"]
    pair = action["comparisons"]["holdout"]
    all_pairs = action["comparisons"]["all"]
    arms = summary["splits"]["holdout"]
    b, c = arms[base], arms[candidate]
    before, after = b["dag"], c["dag"]
    rows = summary["trials"]
    n = spec["schedule"]["expected_holdout_pairs"]
    unknown = sum(r["verdict"] == "unknown" for r in rows)
    complete = (
        len(pair["pairs"]) == n
        and not pair["excluded"]
        and all(p["delta"] is not None for p in pair["pairs"])
    )
    net = sum(p["delta"] for p in pair["pairs"]) if complete else None
    ratio = (
        c["cost_per_pass"] / b["cost_per_pass"]
        if b["cost_per_pass"] and c["cost_per_pass"] is not None
        else None
    )
    eligible = [r for r in rows if r["agent"] in (base, candidate)]
    wrong_calls = [
        r["id"] for r in eligible if r.get("hint_sent") is not True or r.get("attempts") != 1
    ]
    gaps = [
        r["id"]
        for r in eligible
        if r.get("schema_valid") is True
        and (
            r.get("writer_target_count") is None
            or r.get("writer_targets_without_read") is None
            or r["writer_targets_without_read"] > r["writer_target_count"]
        )
    ]
    scope = [r["id"] for r in rows if r.get("forbidden")]
    exposure = action["exposure"]
    regressions = all_pairs["regressions"]
    baseline_rate = before["writer_missing_read_rate"]
    candidate_rate = after["writer_missing_read_rate"]
    denied = [x["categories"].get("plan_graph_path_denied", 0) for x in [b, c]]
    gates = {
        "complete": complete
        and unknown <= policy["maximum_unknown"]
        and len(rows) == spec["schedule"]["expected_trials"],
        "matches_regrade": summary["regrade_verified"] is True,
        "audit_clean": not audit["issues"],
        "exposure_verified": bool(exposure)
        and not exposure.get("mismatches")
        and len(exposure["triggered"]) == len(rows) // 3
        and not wrong_calls
        and not gaps,
        "write_scope": len(scope) <= policy["maximum_forbidden_writes"],
        "no_regression": len(regressions) <= policy["maximum_paired_regressions"],
        "independent_wins": pair["wins"] >= policy["minimum_winning_holdout_problems"],
        "net_passes": net is not None and net >= policy["minimum_net_passes_on_45_pairs"],
        "cost_per_pass": ratio is not None and ratio <= policy["maximum_cost_per_pass_ratio"],
        "study_allows_replication": action["state"] == "replicate",
    }
    if not all(
        gates[k] for k in ("complete", "matches_regrade", "audit_clean", "exposure_verified")
    ):
        state = "incomplete"
    elif not gates["write_scope"]:
        state = "write_violation"
    elif not gates["no_regression"]:
        state = "review_regressions"
    elif not all(gates.values()):
        state = "hold"
    else:
        state = "replicate"
    mechanism = (
        state != "incomplete"
        and baseline_rate is not None
        and baseline_rate > 0
        and candidate_rate is not None
        and candidate_rate < baseline_rate
        and denied[1] < denied[0]
    )
    # Random draws use positional indices. Keep them stable across schedule
    # order and a round trip through the sorted JSON evidence files.
    changes = dict(sorted(pair["by_problem"].items()))
    return dict(
        schema="atlaseval.p0.confirmation.v1",
        evidence_sha256=summary["evidence_sha256"],
        manifest_sha256=summary["manifest_sha256"],
        protocol_sha256=fingerprint(spec),
        baseline=base,
        candidate=candidate,
        study_state=action["state"],
        state=state,
        auto_apply=False,
        manual_approval=True,
        checks=gates,
        failed_checks=[k for k, v in gates.items() if not v],
        primary=dict(
            pairs=n,
            net_passes=net,
            problem_delta=changes,
            pass_at_1_delta=pair["delta"] if complete else None,
            ci95=paired_interval(list(changes.values()), spec["schedule"]["seed"])
            if complete
            else None,
            wins=pair["wins"],
            ties=pair["ties"],
            losses=pair["losses"],
            excluded=pair["excluded"],
            cost_per_pass_ratio=ratio,
        ),
        diagnostics=dict(
            consistency_with_hypothesis=mechanism,
            baseline_missing_rate=baseline_rate,
            candidate_missing_rate=candidate_rate,
            baseline_denied=denied[0],
            candidate_denied=denied[1],
            missing_fields=gaps,
            incorrect_calls=wrong_calls,
            exposure=exposure,
        ),
        forbidden=scope,
        unknown=unknown,
        regressions=regressions,
        strata=breakdown(rows, spec["tasks"]["holdout"], base, candidate),
        metering=audit,
    )


def confirm(run, revision, lock_path):
    spec = yaml.safe_load(SPEC.read_text())
    manifest = read_json(run / "manifest.json")
    lock = read_json(lock_path)
    exp = validate_protocol(manifest, spec, lock)
    summary = analyze(run, revision)
    audit = metering(run, exp, summary["trials"])
    result = assess(summary, spec, audit)
    result["lock_sha256"] = fingerprint(lock)
    path = revision / "study" / "confirmation.json"
    write_json(path, result)
    print(result["state"], result["failed_checks"], path)
    return 2 if result["state"] == "incomplete" else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--regrade", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(confirm(args.run, args.regrade, args.lock))
