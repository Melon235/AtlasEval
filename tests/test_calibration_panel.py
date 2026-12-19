"""Simulated development set and end-to-end tests of independent local signers."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval.calibration import ballots, dataset, panel, pilot
from atlaseval.calibration.tally import agreement
from atlaseval.cli import app
from atlaseval.storage import fingerprint, read_json, write_json


def command(*args, code=0):
    result = CliRunner().invoke(app, ["calibration", *map(str, args)])
    assert result.exit_code == code, (result.output, result.exception)
    return json.loads(result.stdout) if result.stdout else {}


def test_simulated_calibration_and_dataset_verifiable(tmp_path):
    out = tmp_path / "pilot"
    info = command("pilot", "--out", out)
    assert info["origin"] == "simulation" and info["human_reviews"] == 0
    assert info["disagreements"] == 2 and info["pending_disputes"] == 1
    assert command("pilot", "--verify", out, "--summary-sha256", info["summary_sha256"])["verified"]
    s = read_json(out / "summary.json")
    content = s["targets"]["content"]
    process = s["targets"]["process"]
    assert content["status"]["abstained"] == content["status"]["adjudicated"] == 1
    assert process["status"]["disputed"] == 1
    assert content["model"]["matrix"]["fail_pass"] == 1
    assert content["model"]["matrix"]["pass_fail"] == 1
    assert process["model"]["abstained_predictions"] == 1
    assert s["primary_decisions"] == 96 and s["completed_reviews"] == 48
    assert "真人初评 0" in (out / "report.html").read_text()
    check = tmp_path / "check"
    assert command("dataset", out / "dataset.json", "--out", check)["eligible"]
    inventory = read_json(check / "summary.json")
    assert inventory["categories"] == dict(
        correct=6, wrong_content=6, policy_violation=6, incomplete=6
    )
    assert inventory["families"] == 6 and inventory["distinct_problem_clusters"] == 24
    assert inventory["splits"] == {"development": 24}
    assert inventory["observations"] == "missing"
    assert command("dataset", out / "dataset.json", "--verify", check)["verified"]


@pytest.mark.parametrize(
    "field,reason",
    [
        ("family", "cross_split_family"),
        ("source_id", "cross_split_source_id"),
        ("problem", "cross_split_problem"),
        ("prompt", "cross_split_similar"),
    ],
)
def test_dataset_detects_renamed_or_shared_problem(tmp_path, field, reason):
    d = pilot.dataset().model_dump()
    left, right = d["cases"][0], d["cases"][-1]
    right.update(used_for_tuning=False, split="holdout", family="independent")
    assert dataset.inspect(dataset.Dataset.model_validate(d))["eligible"]
    right[field] = left[field]
    if field == "prompt":
        right[field] += " ！。"
    path = tmp_path / "dataset.json"
    write_json(path, d)
    result = command("dataset", path, "--out", tmp_path / "report", code=1)
    assert result["blockers"] > 0
    report = read_json(tmp_path / "report/summary.json")
    assert reason in {row["reason"] for row in report["blockers"]}


def test_release_lineage_and_temporal_split():
    d = pilot.dataset().model_dump()
    d["holdout_from"] = "2027-01-01"
    c = d["cases"][0]
    c.update(split="holdout", sanitized=False, used_for_tuning=False)
    flags = dataset.inspect(dataset.Dataset.model_validate(d))["blockers"]
    assert {"not_sanitized", "holdout_reuse_or_date"} <= {r["reason"] for r in flags}
    c.update(captured="2027-01-01", sanitized=True, used_for_tuning=True)
    with pytest.raises(ValueError, match="blockers"):
        panel._check(dataset.Dataset.model_validate(d))
    c["id"] = d["cases"][1]["id"].upper()
    with pytest.raises(ValueError, match="duplicate"):
        dataset.Dataset.model_validate(d)


def test_declared_performance_is_paired_and_versioned(tmp_path):
    data = pilot.dataset()
    path = tmp_path / "dataset.json"
    write_json(path, data)
    records = tmp_path / "observations.json"
    observations = dict(
        dataset_sha256=data.digest,
        agents=["A", "B"],
        repetitions=1,
        rows=[
            dict(case=case, agent=agent, repeat=1, result=v)
            for case, agent, v in [
                ("dev01", "A", "pass"),
                ("dev01", "B", "fail"),
                ("dev02", "A", "pass"),
                ("dev02", "B", "unknown"),
                ("dev03", "A", "pass"),
                ("dev03", "B", "pass"),
            ]
        ],
    )
    write_json(records, observations)
    args = ["dataset", path, "--results", records]
    command(*args, "--out", tmp_path / "good")
    rows = list(map(json.loads, (tmp_path / "good/performance.jsonl").read_bytes().splitlines()))
    assert rows[0]["observed_spread"] == 1 and rows[1]["observed_spread"] is None
    assert rows[2]["saturated"] and rows[3]["observed_spread"] is None
    for change in (dict(dataset_sha256="f" * 64), dict(rows=observations["rows"] * 2)):
        write_json(records, observations | change)
        command(*args, "--out", tmp_path / "bad", code=2)


@pytest.fixture
def review(tmp_path):
    pytest.importorskip("cryptography")
    # Ephemeral local keys are test signers, never human assessments.
    keys = []
    for role in ("first", "second", "arbiter"):
        record = command("keygen", "--out", tmp_path / role)
        path = Path(record["public"])
        assert not ((path.parent / "reviewer.key").stat().st_mode & 0o077)
        keys.append(path)
    data = pilot.dataset().model_dump()
    data["cases"] = data["cases"][:4]
    path = tmp_path / "dataset.json"
    rubric = tmp_path / "rubric.json"
    write_json(path, data)
    write_json(rubric, ballots.DEFAULT_RUBRIC)
    out = tmp_path / "assignments"
    args = [
        "assign",
        path,
        "--rubric",
        rubric,
        "--first",
        keys[0],
        "--second",
        keys[1],
        "--arbiter",
        keys[2],
    ]
    pinned = command(*args, "--out", out)["panel_sha256"]
    assert command(*args, "--verify", out)["verified"]
    return path, out, ["tally", path, out, "--panel-sha256", pinned]


def responses(request, *, verdict="pass", only=None):
    req = ballots.Packet.model_validate(read_json(request))
    votes = []
    for i, item in enumerate(req.items):
        if only is not None and i != only:
            continue
        votes.append(
            dict(
                id=item.id,
                evidence=list(item.evidence),
                verdict="unknown" if item.missing else verdict,
                reason="private synthetic reason",
            )
        )
    return dict(packet_sha256=req.digest, votes=votes)


def signed(tmp, packet, values, role, label):
    response = tmp / (label + "-answers.json")
    write_json(response, values)
    out = tmp / (label + "-signed.json")
    command("sign", packet, response, "--private-key", tmp / role / "reviewer.key", "--out", out)
    return out


def test_independent_target_and_opaque_ids(review, tmp_path):
    data, out, args = review
    seen = set()
    for role in ("first", "second", "model"):
        for target in ("content", "process"):
            p = out / f"{role}-{target}.json"
            items = read_json(p)["items"]
            for item in items:
                assert item["id"] not in seen
                seen.add(item["id"])
                fields = item["evidence"].keys()
                if target == "content":
                    assert fields <= {"P", "D"} and "P" in fields
                else:
                    assert all(f == "R" or f.startswith("E") for f in fields)
            for path in [p] if role == "model" else [p, p.with_suffix(".html")]:
                text = path.read_text()
                assert not any(
                    k in text
                    for k in [
                        "dev01",
                        "wrong_content",
                        "policy_violation",
                        "finance",
                        "origin_agent",
                    ]
                )
    result = command(*args, "--out", tmp_path / "empty")
    assert result["completed_reviews"] == 0 and result["pending_disputes"] == 0
    s = read_json(tmp_path / "empty/summary.json")
    assert s["targets"]["content"]["model"] is None
    assert s["targets"]["process"]["status"] == {"pending": 4}


def test_adjudication_is_bound_to_original_votes(review, tmp_path):
    data, out, args = review
    left = out / "first-content.json"
    right = out / "second-content.json"
    a = responses(left)
    b = responses(right)
    b["votes"][0]["verdict"] = "fail"
    b["votes"][1]["verdict"] = "abstain"
    first_path = signed(tmp_path, left, a, "first", "first")
    r = signed(tmp_path, right, b, "second", "second")
    pred = tmp_path / "predictions.json"
    write_json(pred, dict(model="custom-model", ballot=responses(out / "model-content.json")))
    inputs = [*args, "--ballot", first_path, "--ballot", r, "--prediction", pred]
    mid = tmp_path / "mid"
    assert command(*inputs, "--out", mid)["pending_disputes"] == 1
    request = mid / "arbiter-content.json"
    assert len(read_json(request)["items"]) == 1
    assert "private synthetic reason" not in request.read_text()
    assert not (mid / "arbiter-process.json").exists()
    results = read_json(mid / "summary.json")
    assert results["targets"]["content"]["confirmed"] == 2
    assert results["targets"]["content"]["model"]["false_accept_rate"] is None
    assert results["targets"]["process"]["model"] is None
    assert results["completed_reviews"] == 0
    assert results["targets"]["content"]["inter_rater"]["agreement"] == pytest.approx(2 / 3)
    z = signed(tmp_path, request, responses(request, verdict="fail"), "arbiter", "third")
    args2 = [*inputs, "--arbitration", z]
    final = tmp_path / "final"
    assert command(*args2, "--out", final)["pending_disputes"] == 0
    assert not (final / "arbiter-content.json").exists()
    s = read_json(final / "summary.json")["targets"]["content"]
    assert s["confirmed"] == 3 and s["model"]["false_accept_rate"] == 1
    assert s["status"]["abstained"] == 1
    assert command(*args2, "--verify", final)["verified"]
    for p in final.iterdir():
        assert b"private synthetic reason" not in p.read_bytes()
    # All original answers for the disputed item are frozen, including their reasons.
    for v in a["votes"]:
        v["reason"] = "all revised"
    a3 = signed(tmp_path, left, a, "first", "replacement-all")
    command(*[a3 if k == first_path else k for k in args2], "--out", tmp_path / "stale", code=2)
    command(*args2, "--ballot", first_path, "--out", tmp_path / "duplicate", code=2)
    raw = read_json(r)
    raw["ballot"]["votes"][0]["reason"] = "forged"
    write_json(r, raw)
    command(*args2, "--out", tmp_path / "forged", code=2)


def test_packet_signer_and_revision_restrictions(review, tmp_path):
    path, out, args = review
    p = out / "first-content.json"
    key = tmp_path / "first/reviewer.key"
    raw = responses(p)
    for patch in [
        dict(verdict="other"),
        dict(evidence=["E1"]),
        dict(evidence=["P"]),
        dict(reason=" "),
    ]:
        vote = dict(raw["votes"][0], **patch)
        write_json(tmp_path / "ans", dict(raw, votes=[vote]))
        command(
            "sign", p, tmp_path / "ans", "--private-key", key, "--out", tmp_path / "bad", code=2
        )
    write_json(tmp_path / "ans", raw)
    command(
        "sign",
        p,
        tmp_path / "ans",
        "--private-key",
        tmp_path / "second/reviewer.key",
        "--out",
        tmp_path / "bad",
        code=2,
    )
    command(
        "assign",
        path,
        "--rubric",
        tmp_path / "rubric.json",
        "--first",
        tmp_path / "first/public.json",
        "--second",
        tmp_path / "first/public.json",
        "--arbiter",
        tmp_path / "arbiter/public.json",
        "--out",
        tmp_path / "duplicate",
        code=2,
    )
    packet = read_json(out / "first-process.json")
    missing = next(item for item in packet["items"] if item["missing"])
    ballot = ballots.Ballot(
        packet_sha256=fingerprint(packet),
        votes=[
            ballots.Answer(id=missing["id"], verdict="pass", reason="rule only", evidence=["R"])
        ],
    )
    with pytest.raises(ValueError, match="observed"):
        ballots.validate(ballots.Packet.model_validate(packet), ballot)
    original = read_json(path)
    write_json(path, dict(original, revision="updated"))
    command(*args, "--out", tmp_path / "stale", code=2)
    write_json(path, original)
    (out / "first-content.html").write_text("changed")
    command(*args, "--out", tmp_path / "modified", code=2)


def test_no_binary_labels_no_metrics():
    pair = agreement([("unknown", "pass"), ("abstain", "unknown"), (None, None)], model=True)
    assert all(
        pair[k] is None
        for k in ("coverage", "agreement", "kappa", "false_accept_rate", "false_reject_rate")
    )


def test_removed_development_items_cannot_be_renamed_into_holdout(tmp_path):
    old = pilot.dataset()
    write_json(tmp_path / "old.json", old)
    current = old.model_dump()
    case = current["cases"].pop()
    current["cases"] = [
        dict(
            case,
            id="fresh",
            family="new",
            problem="novel",
            source_id="outside",
            split="holdout",
            used_for_tuning=False,
            prompt=case["prompt"] + "！",
        )
    ]
    current["revision"] = "new_version"
    write_json(tmp_path / "new.json", current)
    assert dataset.inspect(dataset.Dataset.model_validate(current))["eligible"]
    command(
        "dataset",
        tmp_path / "new.json",
        "--previous",
        tmp_path / "old.json",
        "--out",
        tmp_path / "report",
        code=1,
    )
    check = read_json(tmp_path / "report/summary.json")
    assert check["previous"]["removed"] == 24
    assert "previous_development_similar" in {d["reason"] for d in check["blockers"]}
    stale = old.model_dump()
    stale["cases"][0]["prompt"] = "changed"
    issues = dataset.inspect(dataset.Dataset.model_validate(stale), old)["blockers"]
    assert {x["reason"] for x in issues} == {"dataset_revision_reused", "case_revision_reused"}


def test_different_rubric_cannot_receive_previous_vote(review, tmp_path):
    path, out, args = review
    packet = out / "first-content.json"
    cast = signed(tmp_path, packet, responses(packet), "first", "v1")
    new_rubric = tmp_path / "updated.json"
    write_json(
        new_rubric, ballots.DEFAULT_RUBRIC.model_copy(update={"content": "不同的内容审核标准"})
    )
    public = [tmp_path / name / "public.json" for name in ("first", "second", "arbiter")]
    v2 = tmp_path / "updated"
    panel.assign(path, new_rubric, *public, previous=path, out=v2)
    with pytest.raises(ValueError, match="previous"):
        panel.collect(path, v2, initial=[cast], out=tmp_path / "bad")
    with pytest.raises(ValueError, match="stale"):
        panel.collect(path, v2, initial=[cast], previous=path, out=tmp_path / "bad")
    command(*args, "--out", out / "nested", code=2)
    assert not (out / "nested").exists()


def test_read_only_regression_projection(tmp_path):
    out = tmp_path / "regression"
    command("regress", "--out", out)
    data = dataset.Dataset.model_validate(read_json(out / "review-dataset.json"))
    stats = dataset.inspect(data)
    assert stats["cases"] == 9 and stats["distinct_problem_clusters"] == stats["problems"] == 3
    assert stats["near_duplicate_pairs"] and stats["eligible"]
    frozen = ballots.Panel(
        dataset_sha256=data.digest, rubric=ballots.DEFAULT_RUBRIC, reviewers=None
    )
    request, mapping = ballots.packet(frozen, data, "content", "first")
    fields = {mapping[r.id]: r for r in request.items}
    assert not fields["empty_body_2"].missing and fields["empty_body_2"].evidence["D"] == ""
    assert fields["empty_body_3"].missing
    assert fields["source_mismatch_3"].missing
    assert len({v.evidence["D"] for k, v in fields.items() if k.startswith("protected_input")}) == 1
