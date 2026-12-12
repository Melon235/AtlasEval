"""Shared validation and bounded failure labels for post-run consumers."""

from pathlib import Path

from .domain import Grade, Receipt, Slot
from .ports import InvalidSubmission
from .storage import fingerprint, read_json, snapshot


def verified_grade(trial: Path, slot: Slot, task: dict) -> tuple[Grade, str]:
    raw = read_json(trial / "grade.json")
    g = Grade.model_validate(raw)
    r = g.receipt
    try:
        if (
            r.slot != slot
            or Receipt.model_validate(read_json(trial / "receipt.json")) != r
            or g.checker_digest != task["checker_digest"]
            or r.input_digest != task["input_digest"]
            or (r.files is not None and snapshot(trial / "submission") != r.files)
        ):
            raise ValueError(f"evidence mismatch in {slot.id}")
    except InvalidSubmission as exc:
        raise ValueError(f"unsafe submission in {slot.id}") from exc
    return g, fingerprint(raw)


def category(g: Grade) -> str:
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
