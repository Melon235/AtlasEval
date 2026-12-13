"""Atlas Host projection. No model text, input arguments, paths or native IDs cross the bridge."""

import re
from collections import Counter

_TOOLS = {"file_read", "file_write", "file_edit"}
_DELIVERY_ISSUES = {
    "output_truncated",
    "output_filtered",
    "unfinished_tool_turn",
    "unknown_stop",
    "terminal_output_mismatch",
    "invalid_text",
    "invalid_json",
    "invalid_envelope",
    "invalid_port_type",
    "max_bytes_exceeded",
    "expected_object",
    "missing_field",
    "missing_output",
    "missing_port",
}
_NODE_CODES = {
    "MISSING_REQUIRED_CONTEXT",
    "CONTEXT_DENIED",
    "CONTEXT_SCOPE_MISMATCH",
    "CONTEXT_INVALID",
    "CONTEXT_CORRUPT",
    "BLOCKED_DEPENDENCY",
    "GRAPH_TOOL_FAILED",
    "GRAPH_WORKER_TIMEOUT",
    "GRAPH_WRITE_MISSING",
    "BUDGET_EXHAUSTED",
    "PROVIDER_FAILURE",
    "PROVIDER_USAGE_UNKNOWN",
    "TASK_EXECUTION_FAILED",
}
_REJECTIONS = {
    "profile scope is outside the frozen grant": "PROFILE_SCOPE",
    "write requires coding scope": "WRITER_SCOPE",
    "profile has no structured mutation": "NO_MUTATION_TOOL",
    "profile does not grant the requested file tools": "PROFILE_TOOLS",
    "writer needs unprotected exact read and write grants": "WRITER_PATHS",
    "graph needs tracked regular files": "UNTRACKED_TARGET",
    "graph needs exact file paths": "INEXACT_PATH",
}


def rejection(error):
    if error.reason_code in {"GRAPH_PATH_DENIED", "GRAPH_TOOLS_DENIED"}:
        return _REJECTIONS.get(str(error))
    return None


def _label(content):
    # Only inspect actual failed ToolResultBlocks. A successful read containing the
    # same strings (e.g. documentation or an injection) is not a tool failure.
    if not isinstance(content, str):
        return None
    text = content[:1024]
    if re.fullmatch(r'File "[^\n]+" contains \d+ lines? but offset \d+ exceeds the range\.', text):
        return "READ_OFFSET_RANGE"
    if text.startswith('The target string was not found in "'):
        return "EDIT_NO_MATCH"
    if re.match(r'old_string appears \d+ times in "', text):
        return "EDIT_AMBIGUOUS"
    if text.startswith('Unable to read "'):
        return "READ_BACKEND"
    if text.startswith('Unable to write "'):
        return "WRITE_BACKEND"
    return None


class ObservedWorker:
    """Pass requests and replies through unchanged. Keep only fixed error labels in memory."""

    def __init__(self, adapter, node, labels):
        self._adapter, self._node, self._labels = adapter, node, labels
        self.name = adapter.name

    def _observe(self, messages):
        if not messages or not isinstance(messages[-1].content, (list, tuple)):
            return
        for block in getattr(messages[-1], "content", ()) or ():
            if getattr(block, "type", None) == "tool_result" and block.is_error is True:
                key = (self._node, block.tool_use_id)
                self._labels[key] = _label(block.content)

    async def chat(self, messages, options):
        self._observe(messages)
        return await self._adapter.chat(messages, options)

    def stream(self, messages, options):
        self._observe(messages)
        return self._adapter.stream(messages, options)


def _gate_key(row):
    return (row.get("model_response_id"), row.get("ordinal"), row.get("call_id"), row.get("tool"))


def _decisions(root, run_id):
    from anycode.runstore.store import FilesystemRunStore
    from atlasos.trajectory.reader import TrajectoryReader

    view = TrajectoryReader(FilesystemRunStore(root / "trajectory")).read(run_id)
    if view.conflicts or view.decode_failures:
        raise ValueError("inconsistent action decisions")
    denied = {}
    for event in view.events:
        data = event.data
        if event.event_type != "action_decision" or data.get("decision") != "DENY":
            continue
        c = event.correlation
        key = (c.model_response_id, c.ordinal, c.call_id, c.tool_id)
        # Rejected arguments sometimes have no task identity. A match must
        # still be unique across the entire run, not just the current node.
        if None not in key:
            code = (
                "INVALID_ARGUMENT"
                if data.get("decision_source") == "input_validation"
                else "POLICY_DENIED"
            )
            denied[key] = (c.task_id, code) if key not in denied else (None, None)
    return denied


def _action(a, gate, label):
    if a["status"] == "denied_before_execution":
        code = a.get("reason")
        return "denied", code if code in {
            "GRAPH_SCOPE_DENIED",
            "GRAPH_TOOL_NOT_GRANTED",
        } else "POLICY_DENIED"
    if a["status"] == "completed":
        return "ok", "OK"
    if a["status"] == "interrupted":
        return "error", "INTERRUPTED"
    if a["status"] != "failed":
        return "unknown", "UNKNOWN"
    if gate == "INVALID_ARGUMENT":
        return "invalid", gate
    if gate == "POLICY_DENIED":
        return "denied", gate
    if a.get("uncertain"):
        return "error", "EFFECT_UNCERTAIN"
    if label and (
        (a["tool"] == "file_read" and label.startswith("READ_"))
        or (a["tool"] == "file_edit" and label.startswith("EDIT_"))
        or (a["tool"] in {"file_write", "file_edit"} and label == "WRITE_BACKEND")
    ):
        return "error", label
    return "error", "TOOL_ERROR"


def project(plan, execution, actions, labels, denied):
    # The compiler orders nodes canonically, not in execution order.
    ordered = sorted(plan.nodes, key=lambda n: n.wave_level)
    nodes = {n.node_id: i for i, n in enumerate(ordered, 1)}
    events = []
    for n in ordered:
        record = execution.nodes[n.node_id]
        role = (
            "final"
            if n.node_id == plan.final_node
            else ("writer" if n.write_paths else "reader" if n.read_paths else "other")
        )
        status = {"completed": "ok", "failed": "error"}.get(record.status, "unknown")
        code = (
            record.reason_code
            if record.reason_code in _NODE_CODES
            else ("OK" if status == "ok" else "UNKNOWN")
        )
        events.append(
            dict(node=nodes[n.node_id], kind="worker", name=role, status=status, code=code)
        )
    calls = Counter((a["node_id"], a.get("call_id")) for a in actions)
    keys = Counter(map(_gate_key, actions))
    pending = {}
    for a in actions:
        node = a["node_id"]
        key = _gate_key(a)
        task, gate = denied.get(key, (None, None))
        if keys[key] != 1 or task not in (None, node):
            gate = None
        call = node, a.get("call_id")
        label = labels.get(call) if call[1] and calls[call] == 1 else None
        status, code = _action(a, gate, label)
        name = a["tool"] if a["tool"] in _TOOLS else "other"
        event = dict(node=nodes[node], kind="tool", name=name, status=status, code=code)
        events.append(event)
        # Mirror GraphTools.finish_node. A successful write or edit can clear
        # a failed mutation of this file. A denied preflight was never dispatched.
        if not a.get("path") or name == "other":
            continue
        op = (node, a["path"], "read" if name == "file_read" else "mutation")
        if a["status"] == "failed":
            event["recovered"] = False
            pending.setdefault(op, []).append(event)
        elif status == "ok":
            for previous in pending.pop(op, []):
                previous["recovered"] = True
    return events


def handoff_counts(evidence):
    """Older hosts and malformed observations are unknown, never zero attempts."""
    nodes = evidence.get("execution")
    if not isinstance(nodes, dict) or not nodes:
        return None
    counts = {"checked": 0, "attempted": 0, "corrected": 0}
    for item in nodes.values():
        if not isinstance(item, dict) or "json_handoff" not in item:
            return None
        check = item["json_handoff"]
        if check is None:
            continue
        if (
            not isinstance(check, dict)
            or type(check.get("attempted")) is not bool
            or not isinstance(check.get("status"), str)
        ):
            return None
        if check["status"] == "corrected" and not check["attempted"]:
            return None
        counts["checked"] += 1
        counts["attempted"] += int(check["attempted"])
        counts["corrected"] += int(check["status"] == "corrected")
    return counts


def fenced(text, loads, limit):
    """Corrupt just the wrapper of a valid, bounded terminal value."""
    try:
        loads(text)
    except ValueError:
        return None
    wrapped = "```json\n" + text + "\n```"
    return wrapped if len(wrapped.encode()) <= limit else None


def _delivery_code(record, row):
    """Only corroborated Host categories can override a format-only observation."""
    issue = row.get("delivery_issue") if isinstance(row, dict) else None
    if type(issue) is not str or issue not in _DELIVERY_ISSUES:
        return None
    reason = (
        "MISSING_REQUIRED_CONTEXT"
        if issue in {"missing_port", "missing_output"}
        else "CONTEXT_INVALID"
    )
    if (
        record.status == "failed"
        and record.reason_code == reason
        and getattr(record, "delivery_issue", None) == issue
    ):
        return "CONTEXT_" + issue.upper()
    return None


def handoff_events(plan, execution, evidence, injected):
    records = evidence.get("execution")
    for idx, n in enumerate(sorted(plan.nodes, key=lambda n: n.wave_level), 1):
        node = n.node_id
        row = records.get(node) if isinstance(records, dict) else None
        check = row.get("json_handoff") if isinstance(row, dict) else None
        delivery_code = _delivery_code(execution.nodes[node], row)
        if not isinstance(check, dict) and node not in injected and not delivery_code:
            continue
        status, code = "unknown", "UNKNOWN"
        recovered = None
        if delivery_code:
            # An exact fence restatement can still fail the binding contract.
            status, code, recovered = "invalid", delivery_code, False
        elif isinstance(check, dict) and type(check.get("attempted")) is bool:
            state = check.get("status")
            if state == "corrected" and check["attempted"]:
                status, code, recovered = "invalid", "CONTEXT_INVALID", True
            elif (
                state == "not_needed"
                and execution.nodes[node].status == "completed"
                and node not in injected
            ):
                status, code = "ok", "OK"
            elif state in (
                "not_eligible",
                "disabled",
                "invalid_correction",
                "payload_changed",
                "tool_blocked",
                "incomplete",
            ):
                status, code, recovered = "invalid", "CONTEXT_INVALID", False
        fault = (
            {"fault_effect": "fence_json", "fault_at": injected[node]} if node in injected else {}
        )
        yield dict(
            node=idx,
            kind="context",
            name="json_handoff"
            if isinstance(check, dict) or node in injected
            else "context_delivery",
            status=status,
            code=code,
            recovered=recovered,
            **fault,
        )


def capture(root, plan, execution, evidence, labels, injected=None):
    # Observation must never determine whether the underlying task passed.
    state = "partial" if evidence.get("trajectory_failures") else "complete"
    denied = {}
    actions = evidence["actions"]
    if any(a["status"] == "failed" for a in actions):
        try:
            denied = _decisions(root, execution.run_id)
        except Exception:
            state = "partial"
    try:
        events = project(plan, execution, actions, labels, denied)
        events.extend(handoff_events(plan, execution, evidence, injected or {}))
    except (KeyError, TypeError, ValueError, AttributeError):
        return [], "unavailable"
    if any(e["code"] == "UNKNOWN" for e in events):
        state = "partial"
    return events, state
