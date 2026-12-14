"""Select only missing work from a verified matrix. Never rank competing attempts."""

from dataclasses import dataclass
from pathlib import Path

from . import budget, evidence
from .domain import Execution, Experiment, Grade, Verdict
from .storage import fingerprint, read_json, snapshot

FROZEN = (
    "schema",
    "experiment",
    "tasks",
    "matrix_digest",
    "slots",
    "shard",
    "input_files_sha256",
    "identities",
    "provider_url_digest",
    "python_version",
    "client_image",
    "verifier_image",
)


def classify(g: Grade) -> str:
    r = g.receipt
    if g.verdict != Verdict.UNKNOWN:
        return "keep"
    if r.execution != Execution.INFRA:
        return "review"
    if (
        r.note in {"previous usage unavailable", "not dispatched before stop"}
        and not r.service
        and not any(e.kind in {"model", "tool", "worker", "write"} for e in r.trace)
    ):
        return "deferred"
    if r.service.get("effects") or r.service.get("write_keys"):
        return "review"
    return "interrupted"


def remaining(root, manifest, exp):
    cfg = exp.gateway
    if not cfg:
        return None, None, 0
    bill = read_json(root / "budget.json")
    cap = bill["limit"]
    key = bill["reservation_id"]
    if (bill["currency"], bill["budget_account"]) != (cfg.currency, cfg.budget_account):
        raise ValueError("budget identity mismatch")
    prior = manifest.get("recovery", {}).get("prior_units", 0)
    if (
        type(prior) is not int
        or prior < 0
        or bool(cap) != bool(cfg.run_cost)
        or (cfg.run_cost and budget._units(cap) + prior != budget._units(cfg.run_cost))
    ):
        raise ValueError("inconsistent original run cap")
    uncertain = bill["uncertain"] or abs(bill["unsettled"]) > 1e-10
    known = budget._units(bill["spent_estimate"], cost=True)
    if cfg.budget_account:
        if not key:
            raise ValueError("missing original reservation")
        charged = budget.continuation_charge(cfg, key, cap, uncertain)
        if charged < known:
            raise ValueError("settlement below known usage")
    elif uncertain:
        raise ValueError("cannot verify uncertain usage without the original shared account")
    else:
        charged = known
    left = (budget._units(cap) - charged) if cap else None
    if left is not None and left <= 0:
        raise ValueError("original run budget exhausted")
    return key, (left / budget._SCALE if left is not None else None), prior + charged


@dataclass
class Continuation:
    root: Path
    manifest: dict
    exp: Experiment
    grades: list[Grade]
    seal: dict
    selected: list[str]
    info: dict
    predecessor: str | None
    limit: float | None
    prior_units: int

    def bind(self, current):
        if any(self.manifest[k] != current[k] for k in FROZEN):
            raise ValueError("source, environment or task identity changed since the parent")
        if self.info["blockers"]:
            raise ValueError("; ".join(self.info["blockers"]))
        return {
            "parent_manifest_sha256": fingerprint(self.manifest),
            "parent_seal_sha256": fingerprint(self.seal),
            "parent_engine_digest": self.manifest["engine_digest"],
            "parent_reservation_id": self.predecessor,
            "prior_units": self.prior_units,
            "generation": self.manifest.get("recovery", {}).get("generation", 0) + 1,
            "selected": self.selected,
            "reused": {k: v for k, v in self.seal["grades"].items() if k not in self.selected},
        }

    def reuse(self, target):
        for g in self.grades:
            slot = g.receipt.slot
            if slot.id in self.selected:
                continue
            trial = self.root / "trials" / slot.id
            dest = target / "trials" / slot.id
            dest.mkdir(parents=True)
            for k in ("receipt.json", "grade.json", "trace.jsonl", "analysis.json"):
                (dest / k).write_bytes((trial / k).read_bytes())
            if g.receipt.files is not None:
                snapshot(trial / "submission", dest / "submission")
            _, digest = evidence.verified_grade(dest, slot, self.manifest["tasks"][slot.task])
            if digest != self.seal["grades"][slot.id]:
                raise ValueError("parent evidence changed while copying")


def inspect(root: Path, *, retry_interrupted=False, allow_engine_change=False):
    from .engine import engine_digest

    root = root.resolve()
    manifest, exp, grades = evidence.verify(root)
    seal = read_json(root / "seal.json")
    groups = {k: [] for k in ("keep", "deferred", "interrupted", "review")}
    selected = []
    for g in grades:
        state = classify(g)
        slot = g.receipt.slot.id
        groups[state].append(slot)
        if state == "deferred" or (retry_interrupted and state == "interrupted"):
            selected.append(slot)
    blockers = []
    key, limit, prior = None, None, 0
    if manifest.get("merged"):
        blockers.append("a merged shard matrix has no single original reservation")
    else:
        try:
            key, limit, prior = remaining(root, manifest, exp)
        except ValueError as exc:
            blockers.append(str(exc))
    changed = manifest["engine_digest"] != engine_digest()
    if changed and not allow_engine_change:
        blockers.append("engine changed; inspect versions before --allow-engine-change")
    if not selected:
        blockers.append("no eligible slots selected")
    if not key and (root.parent / f".resume-{fingerprint(seal)}").exists():
        blockers.append("already resumed; use the latest child")
    info = {
        "parent": root.name,
        "parent_manifest_sha256": fingerprint(manifest),
        "planned": len(grades),
        **groups,
        "selected": selected,
        "engine_changed": changed,
        "blockers": blockers,
        "remaining_run_cost": limit,
        "requires_live": bool(exp.gateway and exp.gateway.provider == "openai"),
    }
    if exp.gateway and not manifest.get("merged"):
        bill = read_json(root / "budget.json")
        info["budget"] = {
            k: bill[k]
            for k in (
                "budget_account",
                "reservation_id",
                "limit",
                "currency",
                "spent_estimate",
                "uncertain",
                "unsettled",
            )
        }
    return Continuation(root, manifest, exp, grades, seal, selected, info, key, limit, prior)


def resume(
    root: Path,
    *,
    live=False,
    allow_command=False,
    retry_interrupted=False,
    allow_engine_change=False,
):
    from .engine import execute

    job = inspect(
        root, retry_interrupted=retry_interrupted, allow_engine_change=allow_engine_change
    )
    if job.info["blockers"]:
        raise ValueError("; ".join(job.info["blockers"]))
    return execute(
        job.exp,
        job.root.parent,
        live=live,
        allow_command=allow_command,
        isolate_usage=job.manifest.get("isolate_usage", False),
        continuation=job,
    )


def verify_parent(parent: Path, child: Path):
    """Check the seal link and ensure a child never replaced a scored result."""
    m, exp, grades = evidence.verify(parent)
    current, _, _ = evidence.verify(child)
    link = current.get("recovery")
    seal = read_json(parent / "seal.json")
    if (
        not link
        or link["parent_manifest_sha256"] != fingerprint(m)
        or link["parent_seal_sha256"] != fingerprint(seal)
    ):
        raise ValueError("recovery parent mismatch")
    selected = set(link["selected"])
    deferred = {g.receipt.slot.id for g in grades if classify(g) == "deferred"}
    interrupted = {g.receipt.slot.id for g in grades if classify(g) == "interrupted"}
    if selected not in (deferred, deferred | interrupted):
        raise ValueError("recovery changed a protected result")
    if any(m[k] != current[k] for k in FROZEN) or m.get("isolate_usage", False) != current.get(
        "isolate_usage", False
    ):
        raise ValueError("recovery identity changed")
    if link["parent_engine_digest"] != m["engine_digest"] or link["reused"] != {
        k: v for k, v in seal["grades"].items() if k not in selected
    }:
        raise ValueError("recovery provenance mismatch")
    previous = m.get("recovery", {})
    if link["generation"] != previous.get("generation", 0) + 1:
        raise ValueError("recovery generation mismatch")
    if exp.gateway:
        before, after = (read_json(x / "budget.json") for x in (parent, child))
        incremental = link["prior_units"] - previous.get("prior_units", 0)
        if (
            before["reservation_id"] != link["parent_reservation_id"]
            or (before["reservation_id"] and before["reservation_id"] == after["reservation_id"])
            or incremental < budget._units(before["spent_estimate"], cost=True)
            or (
                exp.gateway.run_cost
                and budget._units(before["limit"]) - incremental != budget._units(after["limit"])
            )
            or any(
                (b["currency"], b["budget_account"])
                != (exp.gateway.currency, exp.gateway.budget_account)
                for b in (before, after)
            )
        ):
            raise ValueError("recovery budget mismatch")
    for slot_id in link["reused"]:
        for k in ("receipt.json", "grade.json", "trace.jsonl", "analysis.json"):
            if (parent / "trials" / slot_id / k).read_bytes() != (
                child / "trials" / slot_id / k
            ).read_bytes():
                raise ValueError("reused artifacts changed")
