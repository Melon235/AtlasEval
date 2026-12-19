"""Publish separate assignments, collect signed ballots and rebuild the result offline."""

from ..external.core import _json
from ..external.protocol import jsonl
from ..storage import fingerprint
from . import ballots, dataset
from .common import TARGETS, publish, read, separate
from .tally import disagreements, tally


def _check(data, previous=None):
    if not dataset.inspect(data, previous)["eligible"]:
        raise ValueError("resolve dataset blockers before assigning reviewers")


def _files(name, request):
    files = {name + ".json": _json(request.model_dump())}
    if request.role != "model":
        files[name + ".html"] = ballots.form(request)
    return files


def _assignments(panel, data, previous=None, **output):
    if panel.previous_sha256 != (previous.digest if previous else None):
        raise ValueError("expected the original --previous dataset")
    _check(data, previous)
    if not panel.reviewers:
        raise ValueError("a real assignment requires an independent reviewer roster")
    files = {"panel.json": _json(panel.model_dump())}
    for role in ("first", "second", "model"):
        for target in TARGETS:
            request, _ = ballots.packet(panel, data, target, role)
            files.update(_files(f"{role}-{target}", request))
    summary = dict(
        schema="atlaseval.assignments.v1",
        panel_sha256=panel.digest,
        cases=len(data.cases),
        dataset_sha256=data.digest,
        rubric_revision=panel.rubric.revision,
    )
    return {**publish(summary, files, **output), "panel_sha256": panel.digest}


def assign(path, rubric, first, second, arbiter, previous=None, **output):
    data = dataset.Dataset.model_validate(read(path))
    prior = dataset.Dataset.model_validate(read(previous)) if previous else None
    panel = ballots.Panel(
        dataset_sha256=data.digest,
        previous_sha256=prior.digest if prior else None,
        rubric=ballots.Rubric.model_validate(read(rubric)),
        reviewers=ballots.Reviewers(
            first=ballots.load_public(first),
            second=ballots.load_public(second),
            arbiter=ballots.load_public(arbiter),
        ),
    )
    return _assignments(panel, data, previous=prior, **output)


def _store(votes, role, request, refs, ballot):
    ballots.validate(request, ballot)
    for vote in ballot.votes:
        key = (refs[vote.id], request.target, role)
        if key in votes:
            raise ValueError("a reviewer voted twice on the same item")
        votes[key] = vote


def _collect(paths, packets, votes):
    receipts = []
    for path in paths:
        signed = ballots.Signed.model_validate(read(path))
        match = packets.get(signed.ballot.packet_sha256)
        if not match:
            raise ValueError("unknown or stale ballot, check assignment and original disputes")
        role, request, refs = match
        ballots.verify_signed(request, signed)
        _store(votes, role, request, refs, signed.ballot)
        receipts.append(fingerprint(signed.model_dump()))
    return sorted(receipts)


def _arbiter_packets(panel, data, votes):
    packets = {}
    for target in TARGETS:
        pending = disagreements(data, target, votes)
        if pending:
            req, refs = ballots.packet(panel, data, target, "arbiter", disputes=pending)
            packets[req.digest] = ("arbiter", req, refs)
    return packets


def _predictions(paths, packets, votes):
    model = None
    targets = set()
    for path in paths:
        pred = ballots.Predictions.model_validate(read(path))
        match = packets.get(pred.ballot.packet_sha256)
        if not match or match[0] != "model" or (model and model != pred.model):
            raise ValueError("model predictions must use one model and its own current packets")
        model = pred.model
        role, request, refs = match
        _store(votes, role, request, refs, pred.ballot)
        targets.add(request.target)
    return model, targets


def _packets(panel, data):
    packets = {}
    for seat in ("first", "second", "model"):
        for target in TARGETS:
            req, refs = ballots.packet(panel, data, target, seat)
            packets[req.digest] = (seat, req, refs)
    return packets


def signed_votes(panel, data, initial, arbitration, *, packets=None):
    packets = packets or _packets(panel, data)
    votes = {}
    initial_hashes = _collect(initial, packets, votes)
    disputes = _arbiter_packets(panel, data, votes)
    arbitration_hashes = _collect(arbitration, disputes, votes)
    return votes, disputes, initial_hashes, arbitration_hashes


def collect(
    path,
    assignments,
    *,
    initial=(),
    arbitration=(),
    predictions=(),
    panel_sha256=None,
    previous=None,
    **output,
):
    from .reports import review_page

    separate(output.get("out"), assignments)

    data = dataset.Dataset.model_validate(read(path))
    panel = ballots.Panel.model_validate(read(assignments / "panel.json"))
    if panel_sha256 and panel.digest != panel_sha256:
        raise ValueError("expected a different frozen panel")
    prior = dataset.Dataset.model_validate(read(previous)) if previous else None
    _assignments(panel, data, previous=prior, verify=assignments)
    packets = _packets(panel, data)
    votes, disputes, initial_hashes, arbitration_hashes = signed_votes(
        panel, data, initial, arbitration, packets=packets
    )
    model, model_targets = _predictions(predictions, packets, votes)
    counts, rows = tally(data, votes, model_targets)
    summary = dict(
        schema="atlaseval.panel-results.v1",
        origin="signed_panel",
        panel_sha256=panel.digest,
        dataset_sha256=data.digest,
        rubric_revision=panel.rubric.revision,
        initial_sha256=initial_hashes,
        arbitration_sha256=arbitration_hashes,
        model=model,
        model_origin="declared_import" if model else None,
        **counts,
    )
    files = {"decisions.jsonl": jsonl(rows), "report.html": review_page(summary, rows)}
    for _, request, _ in disputes.values():
        if not any(r["target"] == request.target and r["status"] == "disputed" for r in rows):
            continue
        files.update(_files("arbiter-" + request.target, request))
    return {
        **publish(summary, files, **output),
        "completed_reviews": counts["completed_reviews"],
        "pending_disputes": sum(r["status"] == "disputed" for r in rows),
    }
