"""Optional, evidence-bound review of sealed trials. The reviewer has no grading or action port."""

import json
import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field

from .budget import reserve
from .diagnosis import review_facts
from .domain import Agent, GatewayConfig, Limits, Record
from .engine import new_id
from .evidence import category, verified_grade, verified_run
from .gateway import Ledger, Meter
from .storage import fingerprint, read_json, write_json

Text = Annotated[str, Field(min_length=4, max_length=500, pattern=r"\S")]


class Proposal(Record):
    evidence: list[str] = Field(min_length=1, max_length=12)
    area: Literal["planning", "budget", "tools", "verification", "context", "instrumentation"]
    hypothesis: Text
    change: Text
    experiment: Text
    risk: Text
    metric: Literal[
        "pass_at_1",
        "tokens_per_success",
        "plan_acceptance",
        "unknown_rate",
        "latency",
        "diagnostic_coverage",
    ]
    confidence: Literal["low", "medium"]


class Review(Record):
    proposals: list[Proposal] = Field(max_length=10)


class Reviewer(Record):
    model: str = Field(pattern=r"^[a-zA-Z0-9._/-]+$")
    gateway: GatewayConfig


SYSTEM = """You review software agents. Return one JSON object with the single key proposals.
Use Chinese for the four free-text fields. Use a short prioritized list of independent,
testable hypotheses. Cite E IDs for one subject per proposal. Cover observed failures first.
Use cross-subject comparisons only to spot patterns. A blocked plan has no worker result.
A second planner attempt indicates a retry. Check first_plan_error separately from the
last schema result. A valid schema alone does not mean a frozen or executed plan.
Controlled interventions are deliberate test conditions. Only triggered rules were
confirmed. A missed or unknown rule cannot explain failure. Distinguish simulated
failures from spontaneous errors. Check for duplicate effects even after a retry.
Diagnosis distinguishes the terminal stage from individual observations. Recovered
calls, blocked dependents and self-reported events cannot establish a root cause.
An empty details list is not evidence of a specific error. A budget wait is not a denial.
Counts do not reveal motives. Do not assume the cause of a failed check, unseen code,
or missing telemetry. For unknown verdicts recommend instrumentation only. Abstain by
returning an empty array when evidence is insufficient. Do not change scores, propose
loosening limits or graders, issue commands, quote private data, or propose deployment.
Use diagnostic_coverage for missing diagnostic fields. Unknown rate means unknown verdicts.
Only propose logging a field if absent from the evidence. Per-request summaries contain
input, output, cached input, reasoning (already in output) and estimated input counts.
Each experiment needs a baseline, a single intervention and a specific success criterion
on held-out tasks. Return no markdown. Every proposal must follow this JSON schema:
""" + json.dumps(Proposal.model_json_schema(), separators=(",", ":"))


def packet(root: Path):
    from .adapters.atlas_dag import safe_fields
    from .agent_trace import project

    manifest, exp, slots, _ = verified_run(root)
    agents = {a.name: (f"S{i}", a) for i, a in enumerate(exp.agents, 1)}
    cases = {k: f"P{i}" for i, k in enumerate(exp.tasks, 1)}
    rows, refs, seen = [], {}, set()
    for i, slot in enumerate(slots, 1):
        if slot.id in seen:
            raise ValueError("duplicate trial")
        seen.add(slot.id)
        trial = root / "trials" / slot.id
        g, digest = verified_grade(trial, slot, manifest["tasks"][slot.task])
        r = g.receipt
        alias, agent = agents[slot.agent]
        t = r.telemetry
        models = [
            e for e in r.trace if e.source == "gateway" and e.kind == "model" and e.status == "ok"
        ]
        denied = [
            e
            for e in r.trace
            if e.source == "gateway" and e.status == "denied" and e.kind == "budget"
        ]
        eid = f"E{i:04d}"
        refs[eid] = {
            "trial": slot.id,
            "agent": slot.agent,
            "task": slot.task,
            "grade_sha256": digest,
        }
        diagnosis = review_facts(g, agent)
        if r.service.get("fault_rules"):
            row = project(g, agent, digest)
            interventions = []
            for rule in row["faults"][:12]:
                item = dict(rule)
                if "event" in item:
                    event = row["events"][item.pop("event") - 1]
                    item["recovered"] = event.get("recovered")
                interventions.append(item)
            diagnosis.update(
                interventions=interventions,
                omitted_interventions=max(0, len(row["faults"]) - len(interventions)),
                duplicate_effects=row["events"][-2].get("duplicate_effects"),
            )
        rows.append(
            dict(
                evidence=eid,
                subject=alias,
                case=cases[slot.task],
                verdict=g.verdict.value,
                execution=r.execution.value,
                category=category(g),
                diagnosis=diagnosis,
                functional=g.functional.value,
                failed_checks=sum(not ok for ok in g.checks.values()),
                checks=len(g.checks),
                out_of_scope=len(g.forbidden),
                changes=len(g.changed),
                duration_ms=r.duration_ms,
                tokens=t.tokens,
                token_limit=agent.limits.tokens,
                requests=t.requests,
                reasoning_tokens=sum(e.reasoning_tokens for e in models)
                if models and all(e.reasoning_tokens is not None for e in models)
                else None,
                tool_calls=t.tool_calls,
                planned_nodes=t.planned_nodes,
                planner_attempts=t.planner_attempts,
                first_plan_error=t.first_plan_error,
                first_plan_error_fields=safe_fields(t.first_plan_error_fields or []),
                plan_schema_valid=t.plan_schema_valid,
                writer_targets_without_read=t.writer_targets_without_read,
                writer_target_count=t.writer_target_count,
                writer_read_hint_sent=t.writer_read_hint_sent,
                plan_frozen=bool(t.plan_digest) if t.planner_attempts is not None else None,
                plan_execution_ok=t.plan_execution_ok,
                plan_error_fields=safe_fields(t.plan_error_fields or []),
                model_calls=[
                    dict(
                        input=e.sent,
                        output=e.received,
                        cached_input=e.cached,
                        reasoning=e.reasoning_tokens,
                        estimated_input=e.estimated_input,
                    )
                    for e in models[:40]
                ],
                model_calls_omitted=max(0, len(models) - 40),
                workers_completed=t.workers_completed,
                sealed_changes=t.sealed_changes,
                denials=len(denied),
                next_input_estimate=denied[0].estimated_input if denied else None,
                remaining_tokens=denied[0].remaining_tokens if denied else None,
            )
        )
    if not rows:
        raise ValueError("no evidence")
    return {"version": 5, "manifest_sha256": fingerprint(manifest), "facts": rows, "refs": refs}


def validate(review: Review, bundle):
    rows = {row["evidence"]: row for row in bundle["facts"]}
    for prop in review.proposals:
        keys = prop.evidence
        if not set(keys) <= rows.keys() or len(set(keys)) != len(keys):
            raise ValueError("missing or duplicate evidence")
        if len({rows[k]["subject"] for k in keys}) != 1:
            raise ValueError("each intervention must target one subject")
        if prop.area != "instrumentation" and any(rows[k]["verdict"] == "unknown" for k in keys):
            raise ValueError("unknown verdicts require instrumentation")
        if (prop.metric == "plan_acceptance" or prop.area == "planning") and not any(
            rows[k]["planned_nodes"] is not None
            or rows[k]["category"].startswith(("plan_", "before_plan_"))
            for k in keys
        ):
            raise ValueError("missing plan evidence")
    return review


def metered_request(dest, spec, facts, *, system=SYSTEM, decoder=Review.model_validate_json):
    cfg = spec.gateway
    if (
        cfg.provider != "openai"
        or cfg.run_cost is None
        or not os.getenv(cfg.key_env)
        or min(cfg.input_per_million, cfg.output_per_million) <= 0
    ):
        raise ValueError("live review needs a trusted provider, key, prices and a separate cap")
    ledger = Ledger(cfg)
    if ledger.reservation(cfg.max_output) > cfg.run_cost:
        raise ValueError("insufficient reviewer reserve")
    meter = Meter(
        ledger, Agent(name="review", kind="chat", limits=Limits(requests=1)), spec.model, 180
    )
    request = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(facts, separators=(",", ":"))},
        ],
        "response_format": {"type": "json_object"},
    }
    write_json(
        dest / "budget.json", {"state": "pending", "currency": cfg.currency, "limit": cfg.run_cost}
    )
    with reserve(ledger, "review-" + dest.name) as reservation:
        code, body = meter.chat(request)
    bill = {
        "budget_account": cfg.budget_account,
        "reservation_id": reservation,
        "state": "uncertain" if ledger.uncertain or ledger.held else "settled",
        "model": spec.model,
        "models_returned": sorted(meter.returned),
        "currency": cfg.currency,
        "limit": cfg.run_cost,
        "estimated_cost": None if ledger.uncertain else ledger.spent,
        "reserved_unsettled": ledger.held,
        "tokens": meter.tokens if not ledger.uncertain else None,
        "config_sha256": fingerprint(spec.model_dump()),
        "trace": [s.model_dump(exclude_none=True) for s in meter.trace],
    }
    write_json(dest / "budget.json", bill)
    if code != 200 or bill["state"] != "settled" or spec.model not in meter.returned:
        raise ValueError("review incomplete, inspect its budget before retrying")
    try:
        answer = json.loads(body)["choices"][0]["message"]["content"]
        if not isinstance(answer, str) or len(answer) > 60000 or os.environ[cfg.key_env] in answer:
            raise ValueError
        return decoder(answer)
    except (IndexError, ValueError, KeyError, TypeError):
        raise ValueError("invalid reviewer response, no candidates published") from None


def run_review(root: Path, *, config=None, live=False, response=None):
    if live != bool(config) or (live and response):
        raise ValueError("use --live with --config, or import --response offline")
    if live:
        reviewer = (
            config
            if isinstance(config, Reviewer)
            else Reviewer.model_validate(yaml.safe_load(config.read_text()))
        )
        run_gateway = read_json(root / "manifest.json")["experiment"].get("gateway") or {}
        if shared := run_gateway.get("budget_account"):
            if reviewer.gateway.budget_account != shared:
                raise ValueError("this review must use the same shared budget")
    bundle = packet(root)
    digest = fingerprint(bundle)
    dest = root / "reviews" / new_id()
    dest.mkdir(parents=True, mode=0o700)
    write_json(dest / "evidence.json", bundle)
    write_json(
        dest / "request.json",
        {"evidence_sha256": digest, "system": SYSTEM, "facts": bundle["facts"]},
    )
    if live:
        review = metered_request(dest, reviewer, bundle["facts"])
    elif response:
        raw = read_json(response)
        if raw.get("evidence_sha256") != digest:
            raise ValueError("response belongs to another evidence snapshot")
        review = Review.model_validate(raw["review"])
    else:
        return dest
    validate(review, bundle)
    candidates = []
    for priority, prop in enumerate(review.proposals, 1):
        cited = [bundle["refs"][k] for k in prop.evidence]
        candidates.append(
            {
                "schema": "atlaseval.rsi.v1",
                "state": "proposed",
                "priority": priority,
                "agent": cited[0]["agent"],
                "evidence": cited,
                "baseline_sha256": digest,
                "intervention": prop.model_dump(exclude={"evidence"}),
                "promotion": {
                    "manual_approval": True,
                    "require_held_out": True,
                    "require_paired_regression": True,
                    "auto_apply": False,
                },
            }
        )
    write_json(
        dest / "review.json",
        {
            "origin": "live" if live else "imported",
            "evidence_sha256": digest,
            "prompt_sha256": fingerprint(SYSTEM),
            "review": review.model_dump(),
        },
    )
    (dest / "candidates.jsonl").write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in candidates)
    )
    return dest
