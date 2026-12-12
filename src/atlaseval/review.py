"""Optional, evidence-bound review of sealed trials. The reviewer has no grading or action port."""

import json
import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field

from .domain import Agent, Experiment, GatewayConfig, Grade, Limits, Receipt, Record, Slot
from .engine import new_id
from .gateway import Ledger, Meter
from .storage import fingerprint, read_json, snapshot, write_json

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


def _category(g):
    r = g.receipt
    if g.verdict == "unknown":
        return "unknown"
    if g.verdict == "pass":
        return "passed"
    if r.note.startswith("atlas graph: "):
        code = r.note.split(": ", 1)[1]
        if not r.telemetry.plan_digest:
            if code in {
                "SCHEMA_INVALID",
                "EMPTY_OUTPUT",
                "JSON_SYNTAX_ERROR",
                "DUPLICATE_JSON_KEY",
                "READ_ONLY_WITH_WRITE_PATHS",
                "UNORDERED_WORKSPACE_ACCESS",
                "FINAL_WORKSPACE_ACCESS_DENIED",
                "GRAPH_PATH_DENIED",
                "GRAPH_TOOLS_DENIED",
            }:
                return "plan_" + code.lower()
            return "before_plan_freeze"
        return "graph_execution"
    if r.execution == "budget_exceeded":
        return "gateway_limit" if r.note.startswith("limit: ") else "agent_limit"
    if g.forbidden:
        return "write_scope"
    return "behavior" if r.execution == "completed" else r.execution.value


def packet(root: Path):
    from .adapters.atlas_dag import safe_fields

    manifest = read_json(root / "manifest.json")
    exp = Experiment.model_validate(manifest["experiment"])
    agents = {a.name: (f"S{i}", a) for i, a in enumerate(exp.agents, 1)}
    cases = {k: f"P{i}" for i, k in enumerate(exp.tasks, 1)}
    rows, refs, seen = [], {}, set()
    for i, item in enumerate(manifest["slots"], 1):
        slot = Slot.model_validate(item)
        if slot.id in seen:
            raise ValueError("duplicate trial")
        seen.add(slot.id)
        trial = root / "trials" / slot.id
        raw = read_json(trial / "grade.json")
        g = Grade.model_validate(raw)
        r = g.receipt
        task = manifest["tasks"][slot.task]
        if (
            r.slot != slot
            or Receipt.model_validate(read_json(trial / "receipt.json")) != r
            or g.checker_digest != task["checker_digest"]
            or r.input_digest != task["input_digest"]
            or (r.files is not None and snapshot(trial / "submission") != r.files)
        ):
            raise ValueError(f"evidence mismatch in {slot.id}")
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
            "grade_sha256": fingerprint(raw),
        }
        rows.append(
            dict(
                evidence=eid,
                subject=alias,
                case=cases[slot.task],
                verdict=g.verdict.value,
                execution=r.execution.value,
                category=_category(g),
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
    return {"version": 2, "manifest_sha256": fingerprint(manifest), "facts": rows, "refs": refs}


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


def _live(dest, config, facts):
    spec = Reviewer.model_validate(yaml.safe_load(config.read_text()))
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
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(facts, separators=(",", ":"))},
        ],
        "response_format": {"type": "json_object"},
    }
    write_json(
        dest / "budget.json", {"state": "pending", "currency": cfg.currency, "limit": cfg.run_cost}
    )
    code, body = meter.chat(request)
    bill = {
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
        return Review.model_validate_json(answer)
    except (IndexError, ValueError, KeyError, TypeError):
        raise ValueError("invalid reviewer response, no candidates published") from None


def run_review(root: Path, *, config=None, live=False, response=None):
    if live != bool(config) or (live and response):
        raise ValueError("use --live with --config, or import --response offline")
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
        review = _live(dest, config, bundle["facts"])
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
