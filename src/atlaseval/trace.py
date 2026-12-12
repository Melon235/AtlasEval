"""Normalize evidence without retaining prompts, tool arguments or completions."""

from collections import Counter
from datetime import datetime

from .domain import Execution, Span, Verdict
from .storage import fingerprint, read_json


def atlas_spans(session):
    for item in (session.get("model_requests") or {}).get("records", []):
        elapsed = None
        if item.get("started_at") and item.get("finished_at"):
            elapsed = max(
                0,
                round(
                    1000
                    * (
                        datetime.fromisoformat(item["finished_at"])
                        - datetime.fromisoformat(item["started_at"])
                    ).total_seconds()
                ),
            )
        yield Span(
            kind="model",
            name=item.get("phase") or "request",
            source="atlas",
            duration_ms=elapsed,
            sent=(item.get("usage") or {}).get("input_tokens"),
            received=(item.get("usage") or {}).get("output_tokens"),
            cached=(item.get("usage") or {}).get("cache_read_input_tokens"),
            status={"COMPLETED": "ok", "FAILED": "error"}.get(item.get("status"), "unknown"),
        )
    for tool in (session.get("main") or {}).get("tool_calls") or []:
        yield Span(kind="tool", name=tool, source="atlas-main")
    for batch in (session.get("delegation") or {}).get("batches", []):
        for child in batch.get("children", []):
            yield Span(
                kind="worker",
                name=child.get("key", "worker"),
                source="atlas",
                status=("ok" if child["success"] else "error")
                if isinstance(child.get("success"), bool)
                else {"completed": "ok", "succeeded": "ok", "failed": "error"}.get(
                    child.get("status"), "unknown"
                ),
                duration_ms=max(0, child["finished_offset_ms"] - child["started_offset_ms"])
                if all(
                    isinstance(child.get(k), int)
                    for k in ("finished_offset_ms", "started_offset_ms")
                )
                else None,
                sent=child.get("total_prompt_tokens"),
                received=child.get("completion_tokens"),
                cached=child.get("cache_hit_tokens"),
            )


def _result_status(result):
    # ATIF payload text and tool-specific return values are deliberately opaque.
    flags = set()
    for row in (result, result.get("extra")):
        if not isinstance(row, dict):
            continue
        if "is_error" in row:
            if type(row["is_error"]) is not bool:
                return "unknown"
            flags.add(row["is_error"])
        if "exit_code" in row:
            if type(row["exit_code"]) is not int:
                return "unknown"
            flags.add(row["exit_code"] != 0)
    return ("error" if True in flags else "ok") if len(flags) == 1 else "unknown"


def atif_spans(path):
    if path.is_file() and not path.is_symlink():
        try:
            for i, step in enumerate(read_json(path)["steps"], 1):
                if not isinstance(step, dict):
                    continue
                calls = [c for c in step.get("tool_calls") or [] if isinstance(c, dict)]
                ids = Counter(
                    c["tool_call_id"] for c in calls if isinstance(c.get("tool_call_id"), str)
                )
                obs = step.get("observation")
                results = obs.get("results") if isinstance(obs, dict) else None
                matched = {}
                for row in results if isinstance(results, list) else []:
                    key = row.get("tool_call_id") if isinstance(row, dict) else None
                    if isinstance(key, str) and key and ids[key] == 1:
                        matched[key] = "unknown" if key in matched else _result_status(row)
                for call in calls:
                    sig = fingerprint(call["arguments"]) if "arguments" in call else None
                    key = call.get("tool_call_id")
                    status = matched.get(key, "unknown") if isinstance(key, str) else "unknown"
                    name = call.get("function_name")
                    if isinstance(name, str):
                        yield Span(
                            kind="tool",
                            name=name[:140],
                            signature=sig,
                            source="atif",
                            step_index=i,
                            status=status,
                        )
        except (ValueError, KeyError, TypeError, AttributeError):
            return


def ratio(n, d):
    return n / d if d else None


def analyze(grade, task, window=None):
    r = grade.receipt
    spans = r.trace
    tools = [s for s in spans if s.kind in ("tool", "write")]
    models = [s for s in spans if s.kind == "model" and s.source == "gateway"]
    measured = [s for s in tools if s.status != "unknown"]
    known = [(s.name, s.signature) for s in tools if s.signature]
    counts = Counter(known)
    failures = [
        (i, s) for i, s in enumerate(tools) if s.status in ("invalid", "error", "fault", "denied")
    ]
    recovered = sum(
        any(
            x.status == "ok" and x.name == s.name and s.signature and s.signature == x.signature
            for x in tools[i + 1 :]
        )
        for i, s in failures
    )
    cached = [s for s in models if s.cached is not None and s.sent is not None]
    required = set(task.required_evidence)
    delivered = [e for s in spans if s.kind == "context" and s.status == "ok" for e in s.evidence]
    actions = [s.time_ms for s in tools if s.time_ms is not None]
    peaks = [s.sent for s in models if s.sent is not None]
    if r.telemetry.main_peak_tokens is not None:
        peaks.append(r.telemetry.main_peak_tokens)
    faulty = [
        s
        for s in spans
        if s.source in {"gateway", "atlas-dag"} and (s.status == "fault" or s.fault_effect)
    ]
    repeated = sum(1 for i in range(2, len(known)) if known[i] == known[i - 1] == known[i - 2])
    labels = []
    if r.execution != Execution.COMPLETED:
        labels.append(r.execution.value)
    if grade.forbidden:
        labels.append("scope_violation")
    if grade.verdict == Verdict.UNKNOWN and not labels:
        labels.append("verification_unavailable")
    if grade.verdict == Verdict.FAIL:
        if r.service.get("duplicate_effects"):
            labels.append("duplicate_side_effect")
        if any(s.kind == "worker" and s.status in {"fault", "error"} for s in spans):
            labels.append("worker_error_observed")
        if failures:
            labels.append("tool_error_observed")
        if repeated:
            labels.append("repeated_call_observed")
        if not labels:
            labels.append("behavior_mismatch")
    evidence = [
        s.span_id
        for s in spans
        if s.fault_effect or s.status in {"denied", "error", "invalid", "fault"}
    ]
    return {
        "categories": labels,
        "evidence": evidence,
        "failed_checks": [k for k, v in grade.checks.items() if not v],
        "indicators": {
            "tool_success": ratio(sum(s.status == "ok" for s in measured), len(measured)),
            "invalid_call": ratio(sum(s.status == "invalid" for s in measured), len(measured)),
            "tool_status_coverage": ratio(len(measured), len(tools)),
            "repeated_call": ratio(len(known) - len(counts), len(known)),
            "loop": ratio(repeated, max(0, len(known) - 2)),
            "recovered_call": ratio(recovered, len(failures))
            if all(s.signature for i, s in failures)
            else None,
            "retry": ratio(sum(s.status == "retry" for s in spans), len(spans))
            if any(s.status == "retry" for s in spans)
            else ratio(
                sum(n - 1 for n in Counter(s.signature for s in models).values()), len(models)
            ),
            "first_action_ms": min(actions, default=None),
            "context_utilization": ratio(max(peaks), window) if peaks else None,
            "evidence_coverage": ratio(len(set(delivered) & required), len(required))
            if delivered
            else None,
            "context_redundancy": ratio(len(delivered) - len(set(delivered)), len(delivered)),
            "cache_hit": ratio(sum(s.cached for s in cached), sum(s.sent for s in cached)),
            "worker_completion": ratio(r.telemetry.workers_completed, r.telemetry.workers_started)
            if r.telemetry.workers_completed is not None
            else None,
            "forbidden_file_share": ratio(len(grade.forbidden), len(grade.changed)),
            "fault_recovery": int(grade.verdict == Verdict.PASS)
            if faulty and grade.verdict != Verdict.UNKNOWN
            else None,
            "faults": len(faulty),
            "duplicate_effects": r.service.get("duplicate_effects"),
        },
    }
