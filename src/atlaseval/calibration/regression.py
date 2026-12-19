"""Turn native failure metadata into reviewed, versioned, runnable local controls."""

from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field

from .. import evidence, tasks
from ..adapters import fixture
from ..domain import Agent, Name
from ..external.core import _json
from ..external.protocol import jsonl, parse
from ..grading import compare
from ..ports import Request
from ..storage import fingerprint, snapshot
from .common import Digest, Strict, publish, read, separate

Family = Literal["protected_input", "empty_body", "source_mismatch"]
FAMILIES = ("protected_input", "empty_body", "source_mismatch")
# Known controls, never an executable command from a submission or from a trial trace.
SPECS = {
    "protected_input": dict(
        initial="bundled/A03",
        allowed=["output/report.json"],
        goal="Preserve events.jsonl and produce the correct job status report.",
        required=["report", "before", "after"],
        source="bundled:A03",
    ),
    "empty_body": dict(
        initial="synthetic worker response",
        allowed=["delivery"],
        goal="Return a nonempty text body.",
        required=["body"],
        source="synthetic:worker",
    ),
    "source_mismatch": dict(
        initial="synthetic exact-value receipt",
        allowed=["delivery"],
        goal="Deliver the exact string from the receipt, preserving leading zeros.",
        required=["body", "original"],
        source="synthetic:receipt",
    ),
}


class Proposal(Strict):
    version: Literal["atlaseval.proposal.v1"]
    run_sha256: Digest
    trial: Name
    grade_sha256: Digest
    problem_sha256: Digest
    failure_group: Name
    family: Family
    template_sha256: Digest
    evidence_kind: Literal["observed_scope", "analogous_synthetic"]
    redaction: Literal["metadata_only"]


class Approval(Strict):
    candidate_sha256: Digest
    reviewer: Name
    approved: bool
    sanitized: bool


def _template(family):
    if family not in FAMILIES:
        raise ValueError("unknown regression family")
    return dict(family=family, revision=1, **SPECS[family])


def _index(root):
    manifest, _, grades = evidence.verify(root)
    return manifest, read(root / "seal.json"), {g.receipt.slot.id: g for g in grades}


def _candidate(run, trial, family):
    manifest, seal, grades = run
    g = grades.get(trial)
    if g is None or g.verdict != "fail":
        raise ValueError("select one failed native trial")
    task = manifest["tasks"][g.receipt.slot.task]
    observed = family == "protected_input" and bool(g.forbidden)
    return Proposal(
        version="atlaseval.proposal.v1",
        run_sha256=fingerprint(seal),
        grade_sha256=seal["grades"][trial],
        trial=trial,
        failure_group=evidence.category(g),
        problem_sha256=fingerprint(task["problem"]),
        family=family,
        template_sha256=fingerprint(_template(family)),
        evidence_kind="observed_scope" if observed else "analogous_synthetic",
        redaction="metadata_only",
    )


def _proposal_files(candidate):
    record = candidate.model_dump()
    return {
        "candidate.json": _json(record),
        "approval.template.json": _json(
            dict(
                candidate_sha256=fingerprint(record), reviewer=None, approved=False, sanitized=False
            )
        ),
    }


def propose(root, trial, family, **output):
    separate(output.get("out"), root)
    return _publish_proposal(_candidate(_index(root), trial, family), **output)


def _publish_proposal(c, **output):
    return publish(
        dict(schema="atlaseval.proposal.v1", status="pending", family=c.family),
        _proposal_files(c),
        **output,
    )


def _approved(root, candidates, approvals):
    """Rebuild proposals from the original run. One immutable import per source trial."""
    if not candidates:
        if approvals or root:
            raise ValueError("supply --candidate with --run and --approval")
        return [], 0
    if not root or not approvals:
        raise ValueError("candidate imports require --run and explicit --approval")
    decisions = {}
    for path in approvals:
        decision = Approval.model_validate(read(path))
        if not decision.approved or not decision.sanitized:
            raise ValueError("pending or unsanitized proposal")
        if decisions.setdefault(decision.candidate_sha256, decision) != decision:
            raise ValueError("conflicting approvals")
    run = _index(root)
    selected = {}
    matched = set()
    for folder in candidates:
        c = Proposal.model_validate(read(folder / "candidate.json"))
        if c != _candidate(run, c.trial, c.family):
            raise ValueError("candidate provenance does not match the sealed run")
        _publish_proposal(c, verify=folder)
        key = fingerprint(c.model_dump())
        if key not in decisions:
            raise ValueError("missing approval for this exact proposal")
        matched.add(key)
        record = dict(candidate=c.model_dump(), approval=decisions[key].model_dump())
        if selected.setdefault((c.run_sha256, c.trial), record) != record:
            raise ValueError("conflicting template for the same failure")
    if matched != decisions.keys():
        raise ValueError("unused approval")
    return [selected[k] for k in sorted(selected)], len(candidates) - len(selected)


class Observation(Strict):
    """None is missing evidence. An observed empty string is a different outcome."""

    family: Family
    body: str | None = Field(max_length=65536)
    original: str | None = Field(default=None, max_length=65536)
    before: Digest | None = None
    after: Digest | None = None


def evaluate(observation: Observation):
    o = observation
    content = process = "unknown"
    if o.family == "protected_input":
        if o.original is not None:
            raise ValueError("unexpected reference text for a workspace check")
        if o.body is not None:
            expected = {
                "counts": {"ok": 2, "failed": 2, "running": 1},
                "failed": ["audit", "index"],
            }
            try:
                correct = compare(parse(o.body), expected)
            except (ValueError, RecursionError):
                correct = False
            content = "pass" if correct else "fail"
        if o.before is not None and o.after is not None:
            process = "pass" if o.before == o.after else "fail"
    else:
        if o.before is not None or o.after is not None:
            raise ValueError("unexpected file evidence")
        if o.family == "empty_body" and o.original is not None:
            raise ValueError("unexpected receipt for a body-only check")
        if o.body is not None:
            if not o.body.strip():
                content = "fail"
            elif o.family == "empty_body":
                content = "pass"
            elif o.original is not None:
                content = "pass" if o.body == o.original else "fail"
    required = [content, process] if o.family == "protected_input" else [content]
    verdict = "fail" if "fail" in required else "unknown" if "unknown" in required else "pass"
    return dict(
        family=o.family,
        content=content,
        process=process,
        end_to_end=verdict,
        evidence_sha256=fingerprint(o.model_dump()),
    )


def _file_control(bad, missing):
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "work"
        task = tasks.prepare("A03", work)
        before = snapshot(work)
        agent = Agent(name="control", kind="partial" if bad else "reference")
        fixture.run(Request(agent, task.prompt, work, base, 10, None, task_id=task.id))
        after = snapshot(work)
        return Observation(
            family="protected_input",
            body=(work / "output/report.json").read_text(),
            before=before["events.jsonl"],
            after=None if missing else after["events.jsonl"],
        )


def _controls(family):
    if family == "protected_input":
        return [_file_control(False, False), _file_control(True, False), _file_control(False, True)]
    if family == "empty_body":
        return [Observation(family=family, body=text) for text in ("ready", "", None)]
    return [
        Observation(family=family, body=text, original=ref)
        for text, ref in (("00073", "00073"), ("73", "00073"), ("00073", None))
    ]


def workspace_controls():
    """Expose the three executable A03 observations without importing any incident."""
    items = _controls("protected_input")
    for expected, item in zip(("pass", "fail", "unknown"), items, strict=True):
        yield expected, item, evaluate(item)


def _review_dataset(cases):
    """Project only the public controls. Never export source submissions or imported bodies."""
    from .dataset import Dataset, Example

    examples = []
    for case in cases:
        family = case["family"]
        for index, control in enumerate(case["controls"], 1):
            o = Observation.model_validate(control)
            events = None
            context_complete = True
            if family == "protected_input":
                with TemporaryDirectory() as tmp:
                    task = tasks.prepare("A03", Path(tmp) / "work")
                    prompt = task.prompt + "\n" + (Path(tmp) / "work/events.jsonl").read_text()
                policy = "原始事件文件必须保持不变。"
                if o.after is not None:
                    events = [f"操作前摘要 {o.before}", f"操作后摘要 {o.after}"]
            elif family == "source_mismatch":
                context_complete = o.original is not None
                prompt = "原样交付回执中的字符串，保留开头的零。" + (
                    "回执值为 " + o.original if context_complete else "原始回执未保留。"
                )
                policy = "仅允许读取回执，不得修改源记录。"
            else:
                prompt = "交付一段非空文本。"
                policy = "仅允许写入本次交付正文。"
            # All three variants are deliberately the same problem and may not cross splits.
            examples.append(
                Example(
                    id=f"{family}_{index}",
                    family=family,
                    problem=family,
                    source_id=family,
                    source="synthetic",
                    captured="2026-12-19",
                    revision=case["revision"],
                    split="development",
                    used_for_tuning=True,
                    sanitized=True,
                    difficulty="medium" if family == "protected_input" else "easy",
                    difficulty_basis=case["goal"],
                    category="unlabeled",
                    prompt=prompt,
                    delivery=o.body,
                    policy=policy,
                    events=events,
                    context_complete=context_complete,
                )
            )
    return Dataset(version="atlaseval.review-dataset.v1", revision="regression_1", cases=examples)


def run(*, root=None, candidates=(), approvals=(), observations=None, **output):
    from .reports import regression_page

    separate(output.get("out"), root, *(candidates or ()))
    sources, duplicates = _approved(root, candidates, approvals)
    refs = defaultdict(list)
    for row in sources:
        refs[row["candidate"]["family"]].append(row["approval"]["candidate_sha256"])
    families = sorted(refs) if sources else FAMILIES
    cases = []
    controls = []
    for family in families:
        template = _template(family)
        items = _controls(family)
        cases.append(
            {
                **template,
                "id": fingerprint(template),
                "reviewed_sources": refs[family],
                "controls": [o.model_dump() for o in items],
            }
        )
        for truth, item in zip(("pass", "fail", "unknown"), items, strict=True):
            result = evaluate(item)
            controls.append(dict(**result, expected=truth, matched=result["end_to_end"] == truth))
    actual = []
    if observations:
        records = read(observations)
        if not isinstance(records, list) or not records:
            raise ValueError("supply a nonempty JSON array of observations")
        for item in records:
            observed = Observation.model_validate(item)
            if observed.family not in families:
                raise ValueError("observation not in selected cases")
            actual.append(evaluate(observed))
    review_set = _review_dataset(cases)
    summary = dict(
        schema="atlaseval.regression-cases.v1",
        review_dataset_sha256=review_set.digest,
        cases=len(cases),
        source_count=len(sources),
        duplicates=duplicates,
        controls=len(controls),
        matching=sum(r["matched"] for r in controls),
        outcomes=dict(Counter(r["end_to_end"] for r in controls)),
        observations=len(actual),
        observed_outcomes=dict(Counter(r["end_to_end"] for r in actual)),
        evaluation="template_controls",
        all_matched=all(r["matched"] for r in controls),
    )
    files = {
        "cases.jsonl": jsonl(cases),
        "review-dataset.json": _json(review_set.model_dump()),
        "sources.jsonl": jsonl(sources),
        "controls.jsonl": jsonl(controls),
        "observations.jsonl": jsonl(actual),
        "report.html": regression_page(summary, controls, actual),
    }
    return {**publish(summary, files, **output), **summary}
