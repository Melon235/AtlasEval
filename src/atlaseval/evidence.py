"""Shared validation and bounded failure labels for post-run consumers."""

from pathlib import Path

from .domain import Experiment, Grade, Receipt, Slot, Task
from .ports import InvalidSubmission
from .storage import fingerprint, read_json, sha, snapshot


def verified_grade(
    trial: Path, slot: Slot, task: dict, revision: Path | None = None
) -> tuple[Grade, str]:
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
    if revision:
        other = read_json(revision / "trials" / slot.id / "grade.json")
        if g != Grade.model_validate(other):
            raise ValueError(f"regrade disagrees in {slot.id}")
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


def validate_matrix(manifest):
    """Validate the complete schedule, also before importing a stopped checkpoint."""
    from .engine import plan

    exp = Experiment.model_validate(manifest["experiment"])
    spec = exp.study
    tasks = manifest["tasks"]
    if set(tasks) != set(exp.tasks) or any(
        Task.model_validate(t).id != k for k, t in tasks.items()
    ):
        raise ValueError("task identities changed")
    if spec:
        spec.check_split({k: t["problem"] for k, t in tasks.items()})
    matrix = fingerprint([manifest["experiment"], [tasks[k] for k in exp.tasks]])
    slots = [Slot.model_validate(s) for s in manifest["slots"]]
    if matrix != manifest["matrix_digest"] or slots != plan(exp):
        raise ValueError("experiment matrix or scheduled slots changed")
    if manifest.get("shard", [1, 1]) != [1, 1]:
        raise ValueError("combine shards before analyzing a run")
    return exp, slots


def verified_run(root: Path, revision: Path | None = None):
    """Verify the full matrix, schedule and optionally the regrade identity offline."""
    manifest = read_json(root / "manifest.json")
    exp, slots = validate_matrix(manifest)
    if manifest.get("schema") == 3 or (root / "seal.json").exists():
        check_seal(root, manifest, slots, allow_missing=True)
    digest = fingerprint(manifest)
    if revision:
        rev = read_json(revision / "revision.json")
        if rev["manifest_digest"] != digest or rev["verifier"] != exp.verifier:
            raise ValueError("regrade does not match run or verifier")
    return manifest, exp, slots, digest


def _derived(root, slots):
    return fingerprint(
        {
            s.id: {
                k: sha((root / "trials" / s.id / k).read_bytes())
                for k in ("trace.jsonl", "analysis.json")
            }
            for s in slots
        }
    )


def seal(root: Path, manifest: dict, slots: list[Slot]):
    """Bind the completed records, including the original verdicts, to their input snapshot."""
    from .storage import write_json

    grades = {}
    for s in slots:
        _, digest = verified_grade(root / "trials" / s.id, s, manifest["tasks"][s.task])
        grades[s.id] = digest
    write_json(
        root / "seal.json",
        {
            "manifest_sha256": fingerprint(manifest),
            "grades": grades,
            "trial_exports_sha256": _derived(root, slots),
            "events_sha256": sha((root / "events.jsonl").read_bytes()),
            "budget_sha256": fingerprint(read_json(root / "budget.json"))
            if manifest["experiment"]["gateway"]
            else None,
        },
    )


def check_seal(root: Path, manifest: dict, slots: list[Slot], *, allow_missing=False):
    """Local consistency check, not an attestation by a third party."""
    if manifest.get("schema") != 3 or not (root / "seal.json").is_file():
        raise ValueError("sealed AtlasEval 0.7 evidence required")
    lock = read_json(root / "seal.json")
    if lock["trial_exports_sha256"] != _derived(root, slots) or lock["events_sha256"] != sha(
        (root / "events.jsonl").read_bytes()
    ):
        raise ValueError("trial exports or events changed")
    if lock["manifest_sha256"] != fingerprint(manifest):
        raise ValueError("sealed manifest changed")
    if set(lock["grades"]) != {s.id for s in slots}:
        raise ValueError("sealed trial set changed")
    if link := manifest.get("recovery"):
        reused = link["reused"]
        chosen = set(link["selected"])
        if (
            not chosen
            or len(chosen) != len(link["selected"])
            or chosen.intersection(reused)
            or chosen.union(reused) != set(lock["grades"])
            or any(lock["grades"][k] != v for k, v in reused.items())
        ):
            raise ValueError("recovery trial provenance mismatch")
    if set(manifest["input_files_sha256"]) != set(manifest["tasks"]):
        raise ValueError("input snapshot set changed")
    try:
        for t, expected in manifest["input_files_sha256"].items():
            if fingerprint(snapshot(root / "inputs" / t)) != expected:
                raise ValueError(f"input changed for {t}")
    except InvalidSubmission as e:
        raise ValueError("unsafe input snapshot") from e
    if manifest["experiment"]["gateway"]:
        if fingerprint(read_json(root / "budget.json")) != lock["budget_sha256"]:
            raise ValueError("budget evidence changed")
    for s in slots:
        grade = root / "trials" / s.id / "grade.json"
        if not grade.is_file():
            if allow_missing:
                continue
            raise ValueError(f"incomplete experiment: missing grade for {s.id}")
        if fingerprint(read_json(grade)) != lock["grades"][s.id]:
            raise ValueError(f"evidence mismatch in {s.id}: original grade changed")


def verify(root: Path, revision: Path | None = None):
    """Return only results whose original grade, receipt and files were verified."""
    manifest, exp, slots, _ = verified_run(root, revision)
    if manifest.get("schema") != 3:
        raise ValueError("sealed AtlasEval 0.7 evidence required")
    grades = []
    for slot in slots:
        trial = root / "trials" / slot.id
        if not (trial / "grade.json").is_file():
            raise ValueError(f"incomplete experiment: missing grade for {slot.id}")
        g, _ = verified_grade(trial, slot, manifest["tasks"][slot.task], revision)
        grades.append(g)
    return manifest, exp, grades
