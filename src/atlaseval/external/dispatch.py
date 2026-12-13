"""Dispatch external tasks with the same model ledger, timeouts and evidence gates."""

import os
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ..adapters.atlas import host_python
from ..adapters.atlas_host import endpoint
from ..budget import reserve
from ..domain import Execution
from ..execution import dispatch
from ..gateway import Ledger
from ..ports import InfrastructureError, Request
from ..storage import fingerprint, sha, write_json
from .campaign import Campaign, schedule
from .core import _json, build_report, summarize
from .protocol import (
    Dataset,
    Observation,
    Run,
    check_files,
    directory,
    document,
    jsonl,
    reward,
    save_new,
)
from .runners import Trial
from .swe import SWEBench
from .tau import TauBench
from .terminal import TerminalBench
from .workspace import environment, grade_patch, repository

SAFE_TELEMETRY = {
    "version",
    "tokens",
    "requests",
    "model",
    "tool_calls",
    "sandbox_provider",
    "sandbox_network_probe",
    "sandbox_host_separation",
    "sandbox_destroyed",
    "planned_nodes",
    "planner_attempts",
    "plan_digest",
}
METER_FIELDS = {
    "estimated_cost",
    "observed_requests",
    "usage_complete",
    "reserved_unsettled",
    "tokens",
}


def require_package(exe, package):
    probe = "import importlib.util,sys;sys.exit(importlib.util.find_spec(sys.argv[1]) is None)"
    with TemporaryDirectory() as folder:
        try:
            subprocess.run(
                [exe, "-I", "-c", probe, package],
                cwd=folder,
                env=environment(folder),
                timeout=15,
                capture_output=True,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"install {package} in the selected interpreter") from exc


def authorize(data, source, cfg, repos, live, allow_command):
    if not allow_command:
        raise ValueError(
            "inspect the trusted runner, inputs and task scripts, then use --allow-command"
        )
    if cfg.paid and not (live and os.getenv(cfg.gateway.key_env, "").strip()):
        raise ValueError(f"paid runs require --live and {cfg.gateway.key_env}")
    suite = data.scope.suite
    kinds = {a.kind for a in cfg.agents}
    bins = []
    if suite == SWEBench.name:
        if not repos:
            raise ValueError("SWE-bench needs --repo-root containing owner/repository")
        if cfg.grade_swe:
            require_package(os.getenv("SWE_BENCH_PYTHON", sys.executable), "swebench")
            bins.append("docker")
    if suite == TerminalBench.name or kinds & {"qwen", "kimi"}:
        bins.extend(["docker", os.getenv("HARBOR_BIN", "harbor")])
    if suite == TauBench.name:
        domain = source.resolve()
        if domain.parent.name != "domains" or domain.parent.parent.name != "tau2":
            raise ValueError("expected DATA_DIR/tau2/domains/<domain>")
        require_package(os.getenv("TAU2_PYTHON", sys.executable), "tau2")
    if "atlas" in kinds:
        require_package(host_python(), "atlasos")
        protocol, host = endpoint()
        url = urlsplit(f"{protocol}://{host}")
        with socket.create_connection((url.hostname, url.port), timeout=4):
            pass
    for exe in bins:
        if not shutil.which(exe):
            raise ValueError(f"missing local runner: {Path(exe).name}")


def _attempt(data, source, config, slot, agent, case, repos, ledger, out):
    started = time.monotonic()
    trial = Trial(data, case, source, config, slot["index"], ledger)
    record = {
        **slot,
        "status": Execution.INFRA.value,
        "reason": "runner_error",
        "reward": None,
        "usage": {},
        "simulator": None,
        "telemetry": {},
        "turns": 0,
    }
    try:
        with TemporaryDirectory(prefix="atlaseval-trial-") as folder:
            root = Path(folder)
            if data.scope.suite == SWEBench.name:
                trial.seed = repository(case, repos)
                record["source_tree"] = trial.seed.identity["source_sha256"]
            req = Request(
                agent,
                "",
                root / "workspace",
                root,
                config.timeout_seconds,
                config.model,
                task_id=case.handle,
                task_faults=[],
                key_env=config.gateway.key_env if config.gateway else "DEEPSEEK_API_KEY",
            )
            result, service = dispatch(req, trial, ledger)
            status = result.status
            if agent.kind == "atlas" and result.note.startswith("atlas graph: "):
                record["graph_failure"] = result.note.removeprefix("atlas graph: ")
            record["telemetry"] = result.telemetry.model_dump(
                mode="json", include=SAFE_TELEMETRY, exclude_none=True
            )
            if result.telemetry.returned_models:
                record["models_sha256"] = fingerprint(sorted(result.telemetry.returned_models))
            record["usage"] = {k: v for k, v in service.items() if k in METER_FIELDS}
            if trial.simulator is not None:
                record["simulator"] = {
                    k: v for k, v in trial.simulator.items() if k in METER_FIELDS
                }
            if status == Execution.COMPLETED and trial.prediction is not None:
                # A failed or budget-rejected agent never gets a fabricated empty submission.
                record["prediction"] = trial.prediction
                status = "pending_verifier"
                if config.grade_swe:
                    record["reason"] = "verifier_error"
                    trial.observation = grade_patch(
                        data,
                        source,
                        trial.prediction,
                        root / "grader",
                        config.verifier_timeout_seconds,
                    )
                    status = Execution.COMPLETED
            if status == Execution.COMPLETED:
                native = trial.observation
                if native is None:
                    raise InfrastructureError("missing verification")
                if native.reward is None:
                    status = Execution.INFRA
                record.update(
                    reward=native.reward, reason=native.reason, native_sha256=native.evidence
                )
            else:
                record["reason"] = str(status)
            record["status"] = str(status)
    except subprocess.TimeoutExpired:
        record.update(status=Execution.TIMEOUT.value, reason="timeout")
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        InfrastructureError,
        IndexError,
    ):
        # Do not publish upstream stdout, exceptions or conversations.
        pass
    record["turns"] = trial.turns
    record["elapsed_ms"] = round(1000 * (time.monotonic() - started))
    write_json(out / "records" / (slot["id"] + ".json"), record)
    return record


def _usage(records, field):
    meters = [r[field] for r in records if r[field] is not None]
    complete = all(m.get("usage_complete", True) for m in meters)
    return {
        "usage_complete": complete,
        "requests": sum(m.get("observed_requests", 0) for m in meters),
        "tokens": sum(
            (r["telemetry"] if field == "usage" else r[field] or {}).get("tokens") or 0
            for r in records
        )
        if complete
        else None,
        "estimated_cost": round(sum(m.get("estimated_cost") or 0 for m in meters), 10)
        if complete
        else None,
    }


def _outputs(data, plan, records):
    runs, usage, predictions = {}, {}, {}
    cases = {v.handle: k for k, v in data.cases.items()}
    for a in plan["agents"]:
        name = a["name"]
        group = [r for r in records if r["agent"] == name]
        trials = []
        patches = {}
        for row in group:
            score = row["reward"]
            if score is not None:
                reward(score)
            if (row["status"] == "completed") != (score is not None):
                raise ValueError("trial outcome mismatch")
            key = cases[row["task"]]
            trials.append(Observation(key, row["index"], score, row["reason"], sha(_json(row))))
            if "prediction" in row:
                pred = row["prediction"]
                if pred["instance_id"] != key or pred["model_name_or_path"] != name:
                    raise ValueError("prediction identity mismatch")
                suffix = f".sample-{row['index'] + 1:03d}" if data.scope.samples > 1 else ""
                patches.setdefault(name + suffix + ".jsonl", []).append(pred)
        predictions.update({filename: jsonl(lines) for filename, lines in patches.items()})
        runs[name] = Run(trials, fingerprint(group), fingerprint(a), plan["config_sha256"])
        usage[name] = {"agent": _usage(group, "usage"), "simulator": _usage(group, "simulator")}
    report, rows = summarize(data, runs)
    source_rows = {sha(_json(r)): r for r in records}
    for row in rows:
        record = source_rows[row["evidence"]]
        row.update(
            {k: record[k] for k in ("id", "status", "elapsed_ms", "turns", "usage", "simulator")}
        )
        row["tokens"] = record["telemetry"].get("tokens")
    report["campaign"] = {
        k: plan[k] for k in ("lane", "name", "model", "config_sha256", "timeout_seconds", "agents")
    }
    report["campaign"].update(gateway=plan["gateway"], accounting=plan["accounting"])
    for agent, stats in report["agents"].items():
        stats["usage"] = usage[agent]
        if "resolved_fraction" in stats and not stats["complete"]:
            stats["resolved_fraction"] = None
    return build_report(report, rows), predictions


def _seal(plan, records, files, predictions):
    return {
        "schema": "atlaseval.execution/1",
        "plan": sha(_json(plan)),
        "records": {r["id"]: sha(_json(r)) for r in records},
        "report": {k: sha(v) for k, v in files.items()},
        "predictions": {k: sha(v) for k, v in predictions.items()},
    }


def run(
    data: Dataset,
    source: Path,
    config: Campaign,
    out: Path,
    *,
    repos=None,
    live=False,
    allow_command=False,
):
    plan = schedule(data, config)
    authorize(data, source, config, repos, live, allow_command)
    if out.resolve().is_relative_to(source.resolve()) or (
        repos and out.resolve().is_relative_to(repos.resolve())
    ):
        raise ValueError("choose an output directory outside the source and repositories")
    ledger = Ledger(config.gateway) if config.gateway else None
    agents = {a.name: a for a in config.agents}
    cases = {case.handle: case for case in data.cases.values()}
    out.mkdir(mode=0o700, parents=True, exist_ok=False)

    def execute(slot):
        return _attempt(
            data,
            source,
            config,
            slot,
            agents[slot["agent"]],
            cases[slot["task"]],
            repos,
            ledger,
            out,
        )

    with reserve(ledger, "benchmark-" + config.name) as hold:
        plan["reservation"] = hold
        write_json(out / "campaign.json", plan)
        with ThreadPoolExecutor(max_workers=config.jobs) as pool:
            records = list(pool.map(execute, plan["slots"]))
    plan["accounting"] = {
        "usage_complete": not ledger or not ledger.uncertain,
        "estimated_cost": None
        if ledger and ledger.uncertain
        else round(ledger.spent, 10)
        if ledger
        else 0,
        "provider": config.gateway.provider if config.gateway else None,
    }
    write_json(out / "campaign.json", plan)
    (_, files), predictions = _outputs(data, plan, records)
    save_new(out / "report", files)
    save_new(out / "predictions", predictions)
    write_json(out / "seal.json", _seal(plan, records, files, predictions))
    return verify_run(data, config, out)


def verify_run(data, config, out, expected=None):
    return verified_records(data, config, out, expected)[0]


def verified_records(data, config, out, expected=None):
    """Return checked in-memory records to avoid reopening mutable paths after verification."""
    directory(out)
    if {p.name for p in out.iterdir()} != {
        "campaign.json",
        "seal.json",
        "records",
        "report",
        "predictions",
    }:
        raise ValueError("unexpected or missing run artifact")
    plan, raw_digest = document(out / "campaign.json")
    lock, digest = document(out / "seal.json")
    if expected is not None and expected != digest:
        raise ValueError("execution seal mismatch")
    if raw_digest != sha(_json(plan)) or digest != sha(_json(lock)):
        raise ValueError("noncanonical execution artifact")
    if {k: v for k, v in plan.items() if k not in {"accounting", "reservation"}} != schedule(
        data, config
    ):
        raise ValueError("changed selection or campaign configuration")
    root = out / "records"
    directory(root)
    if {p.name for p in root.iterdir()} != {s["id"] + ".json" for s in plan["slots"]}:
        raise ValueError("unexpected or missing trial")
    records = []
    for slot in plan["slots"]:
        row, checksum = document(root / (slot["id"] + ".json"))
        if checksum != sha(_json(row)) or any(row[k] != v for k, v in slot.items()):
            raise ValueError("trial bytes or identity mismatch")
        records.append(row)
    (report, files), predictions = _outputs(data, plan, records)
    if lock != _seal(plan, records, files, predictions):
        raise ValueError("execution evidence changed")
    check_files(out / "report", files)
    check_files(out / "predictions", predictions)
    return {
        "slots": len(records),
        "scored": sum(r["reward"] is not None for r in records),
        "pending": sum(r["status"] == "pending_verifier" for r in records),
        "complete": report["complete"],
        "accounting": plan["accounting"],
        "seal_sha256": digest,
        "report": str(out / "report/report.html"),
    }, records
