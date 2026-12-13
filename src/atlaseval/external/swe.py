"""SWE-bench's local dataset, prediction JSONL and aggregate harness report."""

import re
from pathlib import Path

from ..storage import fingerprint, sha
from .protocol import (
    Case,
    Dataset,
    Observation,
    Options,
    Run,
    Scope,
    directory,
    document,
    jsonl,
    parse,
    regular,
    required,
    save_new,
    select,
    unique,
)


def _records(path: Path):
    raw = regular(path)
    if path.suffix == ".jsonl":
        rows = [parse(line) for line in raw.splitlines()]
    elif path.suffix == ".json":
        rows = parse(raw)
    else:
        raise ValueError("expected a local .json or .jsonl file")
    if not isinstance(rows, list):
        raise ValueError("expected a list of SWE-bench records")
    keys = [row["instance_id"] for row in rows]
    unique(keys)
    return dict(zip(keys, rows, strict=True)), sha(raw)


def _single(data: Dataset):
    if data.scope.samples != 1:
        raise ValueError(
            "native SWE-bench requires one prediction per instance. Use benchmark run for repeats"
        )


def predictions(data: Dataset, patches: Path, agent: str, out: Path):
    if data.scope.suite != SWEBench.name:
        raise ValueError("patch export requires swe-bench")
    _single(data)
    directory(patches)
    if {p.name for p in patches.iterdir()} != {key + ".patch" for key in data.cases}:
        raise ValueError("expected exactly one <instance_id>.patch per selected task")
    records = [
        {
            "instance_id": key,
            "model_name_or_path": agent,
            "model_patch": regular(patches / f"{key}.patch", 8 * 1024**2).decode(),
        }
        for key in data.cases
    ]
    save_new(out, {"predictions.jsonl": jsonl(records)})


class SWEBench:
    name = "swe-bench"
    runner = "swebench.harness.run_evaluation"
    default_split = "test"
    metric = "resolved_fraction"
    binding = "instance_ids"

    def load(self, source: Path, scope: Scope, ids: list[str]) -> Dataset:
        if scope.domain:
            raise ValueError("SWE-bench does not accept a domain")
        rows, digest = _records(source)
        cases = {}
        for key in select(set(rows), ids):
            row = rows[key]
            repo = required(row["repo"]).split("/")
            if len(repo) != 2 or not all(re.fullmatch(r"[\w-][\w.-]*", p, re.ASCII) for p in repo):
                raise ValueError("invalid owner/repo")
            if not re.fullmatch("[a-f0-9]{40}", row["base_commit"]):
                raise ValueError("expected full base commit")
            for field in ("problem_statement", "version", "patch", "test_patch"):
                required(row[field])
            for field in ("FAIL_TO_PASS", "PASS_TO_PASS"):
                tests = parse(row[field]) if isinstance(row[field], str) else row[field]
                if not isinstance(tests, list) or not all(isinstance(t, str) and t for t in tests):
                    raise ValueError("invalid SWE-bench test list")
                if field == "FAIL_TO_PASS" and not tests:
                    raise ValueError("no failing tests supplied")
            public = {k: row[k] for k in ("repo", "base_commit", "problem_statement")}
            cases[key] = Case(key, fingerprint(row), public)
        return Dataset(scope, digest, cases)

    def command(self, data: Dataset, source: Path, opt: Options) -> list[str]:
        _single(data)
        if not opt.predictions or opt.model or opt.user_model:
            raise ValueError("swe-bench requires --predictions and no model flags")
        rows, _ = _records(opt.predictions)
        if rows.keys() != data.cases.keys() or not all(
            r["model_name_or_path"] == opt.agent and isinstance(r["model_patch"], str)
            for r in rows.values()
        ):
            raise ValueError("prediction agent, patch or task selection mismatch")
        return [
            "python",
            "-m",
            self.runner,
            "--dataset_name",
            str(source.resolve()),
            "--split",
            data.scope.split,
            "--predictions_path",
            str(opt.predictions.resolve()),
            "--run_id",
            opt.run_id,
            "--max_workers",
            "1",
            "--instance_ids",
            *data.cases,
        ]

    def results(self, data: Dataset, path: Path) -> Run:
        _single(data)
        report, digest = document(path)
        if type(report["schema_version"]) is not int or report["schema_version"] not in (1, 2):
            raise ValueError("unsupported SWE-bench report schema")
        groups = {}
        for name in (
            "resolved",
            "unresolved",
            "empty_patch",
            "error",
            "submitted",
            "incomplete",
            "completed",
            "infra_failure",
            "ambiguous_failure",
        ):
            optional = name in ("infra_failure", "ambiguous_failure")
            ids = unique(report.get(name + "_ids", []) if optional else report[name + "_ids"])
            count = report.get(name + "_instances", len(ids))
            if type(count) is not int or count != len(ids):
                raise ValueError("inconsistent SWE-bench instance count")
            groups[name] = ids
        submitted, missing = groups["submitted"], groups["incomplete"]
        graded = groups["resolved"] | groups["unresolved"]
        errors = groups["error"]
        flagged = groups["infra_failure"] | groups["ambiguous_failure"]
        # The harness may include a malformed per-instance report in both
        # completed_ids and error_ids. It cannot be treated as a valid grade.
        if (
            submitted | missing != set(data.cases)
            or submitted & missing
            or type(report["total_instances"]) is not int
            or report["total_instances"] != len(data.cases)
            or (graded | errors | groups["empty_patch"]) != submitted
            or sum(len(groups[k]) for k in ("resolved", "unresolved", "empty_patch", "error"))
            != len(submitted)
            or not graded <= groups["completed"] <= graded | errors
            or not flagged <= groups["unresolved"] | errors
            or groups["infra_failure"] & groups["ambiguous_failure"]
        ):
            raise ValueError("inconsistent SWE-bench outcomes or task selection")
        observations = []
        for key in sorted(submitted):
            reason = next(
                k
                for k in (
                    "infra_failure",
                    "error",
                    "ambiguous_failure",
                    "empty_patch",
                    "resolved",
                    "unresolved",
                )
                if key in groups[k]
            )
            score = (
                None
                if key in errors or key in groups["infra_failure"]
                else float(key in groups["resolved"])
            )
            observations.append(Observation(key, 0, score, reason, digest))
        return Run(observations, digest)
