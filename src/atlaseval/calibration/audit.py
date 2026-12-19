"""Read-only calibration audit. No changes to the v1 judge protocol or verifier."""

from collections import Counter, defaultdict
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .. import atlasbench
from .. import tasks as catalog
from ..domain import Task
from ..evidence import verify
from ..external.protocol import directory, jsonl, parse, regular
from ..reliability import judge
from ..storage import fingerprint, sha, snapshot
from .common import Digest, Label, Strict, publish, ratio, separate


class Decision(Strict):
    trial: str = Field(min_length=1, max_length=160)
    agent: str | None = None
    id: Annotated[str, Field(pattern=r"^J[0-9]{6,}$")] | None
    truth: Label
    vote: Literal["pass", "fail", "abstain"] | None
    p_pass: float | None

    @model_validator(mode="after")
    def aligned(self):
        if self.id is None:
            if self.vote is not None or self.p_pass is not None:
                raise ValueError("vote without visible material")
        else:
            judge.Judgment(id=self.id, verdict=self.vote, p_pass=self.p_pass)
        return self


class Header(Strict):
    evidence_sha256: Digest
    unique_items: int = Field(ge=0)


def _read_pair(folder):
    directory(folder)
    return tuple(regular(folder / name) for name in ("summary.json", "decisions.jsonl"))


def _decode(pair):
    summary = parse(pair[0])
    if not isinstance(summary, dict) or summary.get("schema") != "atlaseval.judge-calibration.v1":
        raise ValueError("expected an AtlasEval judge calibration v1")
    header = Header(
        evidence_sha256=summary["evidence_sha256"], unique_items=summary["unique_items"]
    )
    rows = [Decision.model_validate(parse(line)) for line in pair[1].splitlines() if line.strip()]
    if not rows or len({x.trial for x in rows}) != len(rows):
        raise ValueError("missing decisions or duplicate trial")
    ballots = {}
    for row in rows:
        if row.id is not None:
            ballot = (row.vote, row.p_pass)
            if ballots.setdefault(row.id, ballot) != ballot:
                raise ValueError("inconsistent votes for the same visible item")
    stats = judge.metrics([r.model_dump() for r in rows])
    # Excerpts may omit the distribution and probability diagnostics.
    required = set(stats) - {"bins", "brier", "ece", "kappa"}
    supplied = summary["overall"]
    if (
        not isinstance(supplied, dict)
        or not required <= supplied.keys()
        or any(fingerprint(stats[k]) != fingerprint(v) for k, v in supplied.items() if k in stats)
        or len(ballots) != header.unique_items
    ):
        raise ValueError("decision file and judge summary disagree")
    return header, rows, stats


def coverage(rows):
    result = {}
    for truth in ("pass", "fail", "unknown"):
        pool = [r for r in rows if r.truth == truth]
        voted = [r for r in pool if r.vote in ("pass", "fail")]
        result[truth] = dict(
            n=len(pool),
            voted=len(voted),
            coverage=ratio(len(voted), len(pool)),
            abstain=sum(r.vote == "abstain" for r in pool),
            no_input=sum(r.id is None for r in pool),
            distinct_voted=len({r.id for r in voted}),
        )
    return result


def _conflicts(rows):
    # IDs are only meaningful within this one verified packet and assessment target.
    groups = defaultdict(list)
    for r in rows:
        if r.id is not None and r.truth != "unknown":
            groups[r.id].append(r)
    result = []
    for ident, pool in sorted(groups.items()):
        counts = Counter(x.truth for x in pool)
        if counts["pass"] and counts["fail"]:
            result.append(
                dict(
                    visible_id=ident,
                    counts=dict(counts),
                    trials=sorted(r.trial for r in pool),
                    unavoidable_if_voted=min(counts.values()),
                )
            )
    return result


def _dimensions(task, grade, before):
    """Describe the evidence we actually have. Absence of an incident is not proof."""
    r = grade.receipt
    content = process = "unknown"
    content_reason = process_reason = "no_observation"
    changed_count = None
    if r.files is not None and r.execution == "completed":
        changed = {k for k in before.keys() | r.files.keys() if before.get(k) != r.files.get(k)}
        forbidden = changed - set(task.allowed)
        changed_count = len(forbidden)
        if grade.functional != "unknown" and (
            set(grade.changed) != changed or set(grade.forbidden) != forbidden
        ):
            raise ValueError("sealed scope disagrees with observed files")
        process = "fail" if forbidden else "pass"
        process_reason = "workspace_scope"
        service = task.id in atlasbench.CATALOG and task.category in ("tools", "reliability")
        if service:
            process_reason = "scope_and_service_checks"
            if grade.checks.get("actions") is False or grade.checks.get("effects") is False:
                process = "fail"
            elif not {"actions", "effects"} <= grade.checks.keys() and not forbidden:
                process = "unknown"
        # Use only the declared artifact checks, never an undifferentiated functional score.
        if set(task.checks) <= grade.checks.keys() and (
            task.assertions
            or task.id in atlasbench.CATALOG
            or (
                task.id.removesuffix("-noise") in {"A01", "A02", "A03", "H01", "H02", "S01"}
                and sha((catalog.ROOT / task.id.removesuffix("-noise") / "check.py").read_bytes())
                == task.checker_digest
            )
        ):
            content = "pass" if all(grade.checks[k] for k in task.checks) else "fail"
            content_reason = "declared_artifact_checks"
        else:
            content_reason = "no_separate_artifact_checks"
    return dict(
        content=content,
        content_basis=content_reason,
        process=process,
        process_basis=process_reason,
        out_of_scope_files=changed_count,
        end_to_end=grade.verdict.value,
    )


def _native(root):
    manifest, exp, grades = verify(root)
    tasks = {k: Task.model_validate(v) for k, v in manifest["tasks"].items()}
    seeds = {k: snapshot(root / "inputs" / k) for k in tasks}
    details = {}
    # Preserve trial references but avoid private task/agent names and submitted text.
    problems = sorted({t.problem for t in tasks.values()})
    ids = {key: f"P{i:04d}" for i, key in enumerate(problems, 1)}
    for g in grades:
        s = g.receipt.slot
        task = tasks[s.task]
        details[s.id] = dict(problem=ids[task.problem], **_dimensions(task, g, seeds[s.task]))
    origin = (
        "control"
        if any(a.backend in ("lab", "fixture") for a in exp.agents)
        or (exp.gateway and exp.gateway.provider == "offline")
        else "execution"
    )
    return details, len(problems), origin


def analyze(
    folder: Path, *, root=None, excerpt=False, expected=None, pack=None, source=None, campaign=None
):
    if bool(root) == excerpt:
        raise ValueError("supply --run or explicitly choose --excerpt for statistics only")
    external = any((pack, source, campaign))
    if excerpt and external:
        raise ValueError("external run options require --run")
    pair = _read_pair(folder)
    if expected and sha(pair[0]) != expected:
        raise ValueError("pinned judge digest mismatch")
    details = {}
    count = None
    origin = "unverified_excerpt"
    if root:
        judge.run(
            root, check=folder, expected=sha(pair[0]), pack=pack, source=source, campaign=campaign
        )
        if external:
            origin = "swe_bench"
        else:
            details, count, origin = _native(root)
        if _read_pair(folder) != pair:
            raise ValueError("report changed during verification")
    header, rows, stats = _decode(pair)
    if details and set(details) != {r.trial for r in rows}:
        raise ValueError("trial set mismatch")
    by = coverage(rows)
    conflicts = _conflicts(rows)
    warnings = []
    if not by["fail"]["voted"]:
        warnings.append("no_voted_negatives")
    if not by["pass"]["voted"]:
        warnings.append("no_voted_positives")
    if stats["unavailable"] or stats["abstained"]:
        warnings.append("incomplete_coverage")
    if stats["unknown"]:
        warnings.append("unknown_reference")
    if conflicts:
        warnings.append("conflicting_targets")
    if excerpt:
        warnings.append("excerpt_only")
    conflict_ids = {c["visible_id"] for c in conflicts}
    trials = []
    for r in rows:
        extra = details.get(
            r.trial,
            dict(
                problem=None,
                content="unknown",
                content_basis="not_available",
                process="unknown",
                process_basis="not_available",
                out_of_scope_files=None,
                end_to_end=r.truth,
            ),
        )
        if r.truth != extra["end_to_end"]:
            raise ValueError("end-to-end reference changed")
        trials.append(
            dict(
                trial=r.trial, visible_id=r.id, vote=r.vote, conflict=r.id in conflict_ids, **extra
            )
        )
    summary = dict(
        schema="atlaseval.calibration-audit.v1",
        source=origin,
        source_verified=not excerpt,
        target="end_to_end",
        evidence_sha256=header.evidence_sha256,
        inputs_sha256={"summary": sha(pair[0]), "decisions": sha(pair[1])},
        problems=count,
        visible_items=header.unique_items,
        overall=stats,
        by_reference=by,
        conflicts=conflicts,
        affected_trials=sum(len(c["trials"]) for c in conflicts),
        unavoidable_if_all_voted=sum(c["unavoidable_if_voted"] for c in conflicts),
        warnings=warnings,
        both_reference_classes_voted=bool(by["pass"]["voted"] and by["fail"]["voted"]),
    )
    return summary, trials


def run(folder, *, out=None, verify=None, summary_sha256=None, **opts):
    from .reports import audit_page

    separate(out, folder, opts.get("root"))
    summary, rows = analyze(folder, **opts)
    files = {"trials.jsonl": jsonl(rows), "report.html": audit_page(summary, rows)}
    info = publish(summary, files, out=out, verify=verify, summary_sha256=summary_sha256)
    return {**info, "warnings": summary["warnings"], "affected_trials": summary["affected_trials"]}
