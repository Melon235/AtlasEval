"""Rebuild a selection from its source before planning, importing, or verifying."""

import json
import re
from collections import Counter
from dataclasses import asdict
from itertools import combinations
from math import comb
from pathlib import Path
from statistics import fmean

from ..storage import fingerprint, sha
from .protocol import (
    BenchmarkAdapter,
    Dataset,
    Options,
    Run,
    Scope,
    check_files,
    document,
    identifier,
    jsonl,
    save_new,
)
from .swe import SWEBench
from .tau import TauBench
from .terminal import TerminalBench

ADAPTERS: dict[str, BenchmarkAdapter] = {
    a.name: a for a in (SWEBench(), TerminalBench(), TauBench())
}


def adapter(name: str) -> BenchmarkAdapter:
    if name not in ADAPTERS:
        raise ValueError(f"unknown suite, choose from {', '.join(ADAPTERS)}")
    return ADAPTERS[name]


def _json(value) -> bytes:
    return (
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode()


def _pack(data: Dataset):
    runner = adapter(data.scope.suite)
    inputs = jsonl({"task_id": c.handle, **c.public} for c in data.cases.values())
    manifest = {
        "schema": "atlaseval.benchmark/1",
        "scope": data.scope.model_dump(),
        "source_sha256": data.source_digest,
        "resources": data.resources,
        "inputs_sha256": sha(inputs),
        "runner": runner.runner,
        "metric": runner.metric,
        "binding": runner.binding,
        "cases": [{"id": c.key, "digest": c.digest, **c.metadata} for c in data.cases.values()],
    }
    return {"manifest.json": _json(manifest), "agent-inputs.jsonl": inputs}


def pack_id(data: Dataset):
    return sha(_pack(data)["manifest.json"])


def prepare(source: Path, scope: Scope, ids: list[str], out: Path) -> Dataset:
    data = adapter(scope.suite).load(source, scope, ids)
    save_new(out, _pack(data))
    return data


def reopen(pack: Path, source: Path, expected: str | None = None) -> Dataset:
    manifest, digest = document(pack / "manifest.json")
    if expected is not None and expected != digest:
        raise ValueError("selection digest differs from the pinned manifest")
    scope = Scope.model_validate(manifest["scope"])
    keys = [c["id"] for c in manifest["cases"]]
    data = adapter(scope.suite).load(source, scope, keys)
    check_files(pack, _pack(data))
    return data


def plan(data: Dataset, source: Path, options: Options):
    identifier(options.run_id)
    identifier(options.agent)
    for model in (options.model, options.user_model):
        if model is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,150}", model):
            raise ValueError("expected a provider/model name")
    runner = adapter(data.scope.suite)
    return {
        "manifest_sha256": pack_id(data),
        "executed": False,
        "budget_enforced": False,
        "argv": runner.command(data, source, options),
    }


def _normalize(data: Dataset, label: str, run: Run):
    slots = {}
    n = data.scope.samples
    for row in run.observations:
        slot = (row.task, row.index)
        if row.task not in data.cases or type(row.index) is not int or not 0 <= row.index < n:
            raise ValueError("unexpected task or trial outside the declared sample count")
        if slot in slots:
            raise ValueError("duplicate task/trial")
        slots[slot] = asdict(row)
    rows = []
    for key in data.cases:
        for i in range(n):
            entry = slots.get(
                (key, i), dict(task=key, index=i, reward=None, reason="missing", evidence=None)
            )
            rows.append({"agent": label, **entry, "task": data.cases[key].handle})
    return rows


def _stats(data: Dataset, run: Run, rows: list[dict]):
    scores = [r["reward"] for r in rows if r["reward"] is not None]
    complete = len(scores) == len(rows)
    mean = fmean(scores) if scores else None
    n = data.scope.samples
    stats = {
        "agent_sha256": run.identity,
        "conditions_sha256": run.conditions,
        "expected": len(rows),
        "scored": len(scores),
        "received": len(run.observations),
        "reasons": dict(Counter(r["reason"] for r in rows)),
        "observed_mean": mean,
        "complete": complete,
        "score": mean if complete else None,
    }
    if data.scope.suite == SWEBench.name:
        # Retain the native fixed denominator even with empty patches or infra
        # failures. The complete-case comparison column remains unavailable.
        stats["resolved_fraction"] = scores.count(1.0) / len(rows)
    if data.scope.suite == TauBench.name and complete:
        successes = Counter(r["task"] for r in rows if r["reward"] >= 1 - 1e-6)
        stats["pass_hat_k"] = {
            str(k): fmean(comb(successes[data.cases[t].handle], k) / comb(n, k) for t in data.cases)
            for k in range(1, n + 1)
        }
    return stats


def _comparison(left: str, right: str, stats: dict, rows: dict, n: int):
    a, b = stats[left], stats[right]
    pair = {"left": left, "right": right}
    if not (a["complete"] and b["complete"]):
        return {**pair, "blocked": "incomplete"}
    if a["conditions_sha256"] != b["conditions_sha256"]:
        return {**pair, "blocked": "different_conditions"}
    if a["receipt_sha256"] == b["receipt_sha256"]:
        return {**pair, "blocked": "same_receipt"}
    # Samples have no shared seed guarantee. Pair only at task level.
    differences = []
    for start in range(0, len(rows[left]), n):
        x, y = (
            fmean(r["reward"] for r in rows[label][start : start + n]) for label in (left, right)
        )
        differences.append(y - x)
    return {
        **pair,
        "blocked": None,
        "delta": fmean(differences),
        "right_wins": sum(d > 1e-12 for d in differences),
        "ties": sum(abs(d) <= 1e-12 for d in differences),
        "left_wins": sum(d < -1e-12 for d in differences),
    }


def analyze(data: Dataset, results: list[str]):
    runner = adapter(data.scope.suite)
    runs = {}
    for spec in sorted(results):
        name, sep, filename = spec.partition("=")
        identifier(name)
        if name in runs or not sep or not filename:
            raise ValueError("provide one unique --result LABEL=PATH per agent")
        runs[name] = runner.results(data, Path(filename))
    return summarize(data, runs)


def summarize(data: Dataset, runs: dict[str, Run]):
    runner = adapter(data.scope.suite)
    stats, rows = {}, {}
    for name, run in sorted(runs.items()):
        rows[name] = _normalize(data, name, run)
        stats[name] = _stats(data, run, rows[name])
        stats[name]["receipt_sha256"] = run.receipt
    if not stats:
        raise ValueError("at least one --result LABEL=PATH is required")
    report = {
        "schema": "atlaseval.benchmark-scores/1",
        "manifest_sha256": pack_id(data),
        "scope": data.scope.model_dump(),
        "independent_grading": False,
        "official_submission": False,
        "binding": runner.binding,
        "metric": runner.metric,
        "tasks": len(data.cases),
        "agents": stats,
        "complete": all(s["complete"] for s in stats.values()),
        "comparisons": [
            _comparison(a, b, stats, rows, data.scope.samples) for a, b in combinations(stats, 2)
        ],
    }
    records = [entry for group in rows.values() for entry in group]
    for index, entry in enumerate(records, 1):
        entry["id"] = f"X-{index:06d}"
    return report, records


def _facts(report, rows):
    """Use the same claim envelope as knowledge exports, with external provenance."""
    scope = report["scope"]
    by_agent = {label: [] for label in report["agents"]}
    for row in rows:
        by_agent[row["agent"]].append(row["id"])
    for label, stats in report["agents"].items():
        digest = report["trials_sha256"]
        uid = fingerprint([report["manifest_sha256"], digest, label, stats["receipt_sha256"]])
        score = (
            f"{report['metric']} 为 {stats['score']:.2%}" if stats["complete"] else "完整成绩暂缺"
        )
        statement = (
            f"{scope['suite']} 的 {stats['expected']} 次计划试验中，"
            f"{stats['scored']} 次获得有效判分，{score}。"
        )
        yield {
            "schema": "atlaseval.knowledge.v1",
            "kind": "fact",
            "id": "K-" + uid[:20],
            "topic": "benchmark",
            "source": "external",
            "auto_apply": False,
            "condition": scope["split"],
            "statement": statement,
            "scope": scope,
            **({"campaign": report["campaign"]} if "campaign" in report else {}),
            "manifest_sha256": report["manifest_sha256"],
            "evidence_sha256": digest,
            "refs": by_agent[label],
            "problems": report["tasks"],
            "independent_grading": False,
            "official_submission": False,
            "binding": report["binding"],
            "metric": report["metric"],
            "agent": label,
            **stats,
        }


def artifacts(data: Dataset, results: list[str]):
    return build_report(*analyze(data, results))


def build_report(report, rows):
    from .report import render

    trials = jsonl(rows)
    report["trials_sha256"] = sha(trials)
    facts = jsonl(_facts(report, rows))
    files = {
        "scores.json": _json(report),
        "trials.jsonl": trials,
        "knowledge.jsonl": facts,
        **render(report, rows),
    }
    return report, files
