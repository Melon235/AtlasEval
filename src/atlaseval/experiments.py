"""Offline experiment history and deterministic shared-nothing shard reduction."""

import shutil
from pathlib import Path

from .domain import Experiment, Grade, Slot
from .engine import new_id, plan
from .evidence import check_seal, seal, verify
from .storage import fingerprint, read_json, snapshot, write_json


def combine(roots: list[Path], out: Path):
    manifests = [read_json(r / "manifest.json") for r in roots]
    first = manifests[0]
    exp = Experiment.model_validate(first["experiment"])
    expected = [s.model_dump() for s in plan(exp)]
    count = len(roots)
    if sorted(m["shard"] for m in manifests) != [[i + 1, count] for i in range(count)]:
        raise ValueError("missing or duplicated shards")
    if any(
        m["slots"] != expected
        or any(
            m[k] != first[k]
            for k in (
                "schema",
                "matrix_digest",
                "engine_digest",
                "tasks",
                "experiment",
                "verifier_image",
                "python_version",
                "identities",
                "input_files_sha256",
                "client_image",
                "provider_url_digest",
            )
        )
        for m in manifests
    ):
        raise ValueError("different experiment, engine or input")
    if count < 2:
        raise ValueError("combine requires at least two shards")
    mapping = {}
    for root, m in zip(roots, manifests, strict=True):
        if any(p.is_symlink() for p in root.rglob("*")):
            raise ValueError("links in shard directory")
        index = m["shard"][0] - 1
        check_seal(root, m, plan(exp)[index::count])
        for raw in expected[index::count]:
            slot = Slot.model_validate(raw)
            trial = root / "trials" / slot.id
            grade = Grade.model_validate(read_json(trial / "grade.json"))
            r = grade.receipt
            if (
                r.slot != slot
                or r.input_digest != m["tasks"][slot.task]["input_digest"]
                or grade.checker_digest != m["tasks"][slot.task]["checker_digest"]
            ):
                raise ValueError("mismatched receipt")
            if read_json(trial / "receipt.json") != r.model_dump(mode="json"):
                raise ValueError("receipt differs from scored copy")
            if r.files is not None and snapshot(trial / "submission") != r.files:
                raise ValueError("modified submission")
            mapping[slot.id] = trial
    target = out.resolve() / (exp.name + "-merged-" + new_id())
    target.mkdir(parents=True, mode=0o700)
    write_json(
        target / "manifest.json",
        {**first, "shard": [1, 1], "merged": [fingerprint(m) for m in manifests]},
    )
    shutil.copytree(roots[0] / "inputs", target / "inputs")
    for name, trial in mapping.items():
        shutil.copytree(trial, target / "trials" / name)
    if exp.gateway:
        budgets = [read_json(root / "budget.json") for root in roots]
        write_json(
            target / "budget.json",
            {
                "currency": exp.gateway.currency,
                "spent_estimate": sum(x["spent_estimate"] for x in budgets),
                "unsettled": sum(x["unsettled"] for x in budgets),
                "uncertain": any(x["uncertain"] for x in budgets),
                "limit": None,
            },
        )
    with (target / "events.jsonl").open("w") as merged:
        for root in roots:
            merged.write((root / "events.jsonl").read_text())
    seal(target, read_json(target / "manifest.json"), plan(exp))
    return target


def compare(left: Path, right: Path):
    from .analysis import aggregate
    from .metrics import summarize

    m, old_exp, old_grades = verify(left)
    n, new_exp, new_grades = verify(right)
    for key in (
        "tasks",
        "provider_url_digest",
        "verifier_image",
        "client_image",
        "engine_digest",
        "python_version",
        "atlaseval_version",
        "identities",
        "input_files_sha256",
    ):
        if m[key] != n[key]:
            raise ValueError("incompatible " + key)
    # Only the display name of the experiment may differ. Changes to agents or
    # their options belong in a predeclared study, never a silent name join.
    for key, value in m["experiment"].items():
        if key != "name" and value != n["experiment"].get(key):
            raise ValueError("incompatible " + key)

    def observed(grades):
        return {
            (g.receipt.slot.agent, model)
            for g in grades
            for model in (g.receipt.telemetry.returned_models or [])
        }

    if observed(old_grades) != observed(new_grades):
        raise ValueError("incompatible returned model identities")
    a = aggregate(old_exp, m, old_grades, summarize(old_exp, old_grades))
    b = aggregate(new_exp, n, new_grades, summarize(new_exp, new_grades))
    if a["excluded"] or b["excluded"]:
        raise ValueError("cannot compare incomplete experiments")
    delta = {}
    for name in sorted(a["agents"].keys() & b["agents"].keys()):
        old, new = (s["agents"][name] for s in (a, b))
        delta[name] = {
            key: new[key] - old[key]
            if new.get(key) is not None and old.get(key) is not None
            else None
            for key in [
                "pass_at_1",
                "pass_all_k",
                "median_ms",
                "mean_tokens",
                "estimated_per_success",
            ]
        }
    if not delta:
        raise ValueError("no common agent names")
    return delta


def history(root: Path):
    for path in sorted(root.glob("*/manifest.json"), reverse=True):
        manifest = read_json(path)
        summary = path.parent / "summary.json"
        yield {
            "id": path.parent.name,
            "date": manifest["created"],
            "name": manifest["experiment"]["name"],
            "model": manifest["experiment"].get("model"),
            "version": manifest.get("atlaseval_version", "unknown"),
            "digest": manifest.get("matrix_digest"),
            "shard": manifest.get("shard", [1, 1]),
            "summary": read_json(summary) if summary.exists() else None,
        }
