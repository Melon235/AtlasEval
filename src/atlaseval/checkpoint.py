"""Import stopped local attempts into a separate sealed snapshot. Never invoke a backend."""

import os
import platform
import tempfile
from pathlib import Path

from . import engine, evidence, grading, tasks
from .domain import Execution, Receipt, Task
from .ports import InvalidSubmission
from .storage import fingerprint, read_json, snapshot, write_json


def _stopped(root, manifest):
    if (root / "seal.json").exists():
        raise ValueError("already sealed; use resume")
    check = read_json(root / "checkpoint.json")
    if manifest["schema"] != 3 or check["manifest_sha256"] != fingerprint(manifest):
        raise ValueError("checkpoint manifest mismatch")
    if os.name != "posix" or check["host"] != fingerprint(platform.node()):
        raise ValueError("verify the stopped owner on the original POSIX host")
    pid = check["owner"]
    if type(pid) is not int or not 1 <= pid < 2**31:
        raise ValueError("invalid checkpoint owner")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return check
    raise ValueError("checkpoint owner is still active")


def _read_trial(source, slot, task, manifest, exp, trust_local, tmp):
    """Reuse committed grades and finish grading committed receipts only."""
    digest = fingerprint(manifest)
    trial = source / "trials" / slot.id
    reused = manifest.get("recovery", {}).get("reused", {}).get(slot.id)
    cp = trial / "checkpoint.json"
    state = read_json(cp) if cp.exists() else {}
    if state and state["manifest"] != digest:
        raise ValueError("slot checkpoint mismatch")
    if reused or "grade" in state:
        g, actual = evidence.verified_grade(trial, slot, manifest["tasks"][slot.task])
        if actual != (reused or state["grade"]):
            raise ValueError("committed grade changed")
        return "reused" if reused else "scored", g
    if "receipt" in state:
        raw = read_json(trial / "receipt.json")
        r = Receipt.model_validate(raw)
        if (
            fingerprint(raw) != state["receipt"]
            or r.slot != slot
            or r.input_digest != task.input_digest
        ):
            raise ValueError("receipt checkpoint mismatch")
        if r.execution == Execution.COMPLETED:
            if r.files is None or snapshot(trial / "submission") != r.files:
                raise ValueError("checkpoint submission changed")
            if exp.verifier == "trusted" and not trust_local:
                raise ValueError("trusted receipt needs --trust-local to finish grading")
            checker = tasks.path(task.id) / "check.py"
            if exp.verifier == "trusted" and tasks.is_private_checker(checker):
                raise ValueError("private task bundles require Docker verification")
            current = tasks.prepare(task.id, tmp / slot.id, exp.cases)
            if current != task:
                raise ValueError("checkpoint task or verifier changed")
        phase = "receipt"
    else:
        started = trial / "started.json"
        if started.exists() and read_json(started) != {"manifest": digest, "slot": slot.id}:
            raise ValueError("invalid start marker")
        if state or (trial / "grade.json").exists():
            raise ValueError("missing checkpoint for a recorded grade")
        active = (
            started.exists() or (trial / "receipt.json").exists() or (trial / "submission").exists()
        )
        phase = "interrupted" if active else "deferred"
        r = Receipt(
            slot=slot,
            execution=Execution.INFRA,
            duration_ms=0,
            input_digest=task.input_digest,
            note="process stopped after dispatch" if active else "not dispatched before stop",
        )
    agent = next(a for a in exp.agents if a.name == slot.agent)
    grade = grading.score(
        task,
        agent,
        r,
        source / "inputs" / task.id,
        trial / "submission",
        engine.VERIFIERS[exp.verifier],
    )
    return phase, grade


def _bill(root, meta, exp, known):
    cfg = exp.gateway
    if (root / "budget.json").exists():
        bill = read_json(root / "budget.json")
        if (bill["reservation_id"], bill["limit"]) != (meta["reservation_id"], meta["limit"]):
            raise ValueError("budget checkpoint mismatch")
        if bill["spent_estimate"] + 1e-8 < known:
            raise ValueError("budget below known charges")
        return bill
    # A hard exit may leave in-flight usage. Do not release or settle a reservation here.
    return dict(
        spent_estimate=round(known, 10),
        budget_account=cfg.budget_account,
        reservation_id=meta["reservation_id"],
        currency=cfg.currency,
        limit=meta["limit"],
        uncertain=True,
        unsettled=None,
    )


def recover(root: Path, *, trust_local=False):
    root = root.resolve()
    manifest = read_json(root / "manifest.json")
    meta = _stopped(root, manifest)
    exp, slots = evidence.validate_matrix(manifest)
    target = root.with_name(root.name + "-checkpoint")
    if target.exists():
        raise ValueError("checkpoint already imported; use the sealed snapshot")
    old = manifest.get("recovery", {}).get("reused", {})
    audit = dict(
        manifest_sha256=fingerprint(manifest),
        states={},
        import_engine_digest=engine.engine_digest(),
    )
    # Publish only a complete snapshot. The abandoned source stays byte-for-byte intact.
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".recover-") as work:
        tmp = Path(work)
        output = tmp / "sealed"
        known = 0.0
        try:
            for key in exp.tasks:
                files = snapshot(root / "inputs" / key, output / "inputs" / key)
                if fingerprint(files) != manifest["input_files_sha256"][key]:
                    raise ValueError("checkpoint inputs changed")
            for slot in slots:
                task = Task.model_validate(manifest["tasks"][slot.task])
                phase, g = _read_trial(root, slot, task, manifest, exp, trust_local, tmp)
                audit["states"][slot.id] = phase
                r = g.receipt
                if slot.id not in old:
                    known += r.service.get("estimated_cost") or 0
                trial = output / "trials" / slot.id
                if r.files is not None:
                    if (
                        snapshot(root / "trials" / slot.id / "submission", trial / "submission")
                        != r.files
                    ):
                        raise ValueError("checkpoint submission changed during import")
                if phase == "reused":
                    for k in ("receipt.json", "grade.json", "analysis.json", "trace.jsonl"):
                        (trial / k).parent.mkdir(parents=True, exist_ok=True)
                        (trial / k).write_bytes((root / "trials" / slot.id / k).read_bytes())
                else:
                    write_json(trial / "receipt.json", r)
                    write_json(trial / "grade.json", g)
                    engine.persist_analysis(trial, g, task, exp)
                engine.event(output, "checkpoint_import", slot, state=phase)
        except InvalidSubmission as exc:
            raise ValueError("unsafe checkpoint files") from exc
        if exp.gateway:
            write_json(output / "budget.json", _bill(root, meta, exp, known))
        recovered = {**manifest, "checkpoint_import": audit}
        write_json(output / "manifest.json", recovered)
        evidence.seal(output, recovered, slots)
        evidence.verify(output)
        output.rename(target)
    return target
