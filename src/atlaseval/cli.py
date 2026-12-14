"""AtlasEval command line."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import typer
import yaml
from pydantic import ValidationError

from .adapters.atlas import project
from .config import load
from .engine import execute, plan, regrade
from .external.cli import commands as benchmark_commands
from .mcp_bench.cli import commands as mcp_commands
from .metrics import context_summary
from .reliability.cli import register as reliability_commands
from .report import render
from .storage import read_json, write_json

app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Evaluate software agents and inspect runtime evidence.",
)


@contextmanager
def errors():
    try:
        yield
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as e:
        if isinstance(e, ValidationError):
            typer.echo(str(e.errors(include_input=False, include_url=False)), err=True)
        else:
            typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2) from e


app.add_typer(benchmark_commands(errors), name="benchmark")
app.add_typer(mcp_commands(), name="mcp")
reliability_commands(app, errors)


@app.command("budget")
def budget(
    name: str,
    init: float | None = typer.Option(None, min=0),
    spent: float = typer.Option(0.0, min=0),
    currency: str = "CNY",
    provider: str = "openai",
):
    """Show a shared account. --init CAP creates it once, with optional --spent."""
    from .budget import account

    with errors():
        typer.echo(
            json.dumps(
                account(name, limit=init, spent=spent, currency=currency, provider=provider),
                indent=2,
            )
        )


@app.command("reconcile")
def reconcile_budget(
    name: str,
    reservation: str,
    charged: float = typer.Option(..., min=0),
    confirm_stopped: bool = False,
):
    """Settle one interrupted/uncertain reservation against a verified bill."""
    from .budget import reconcile

    with errors():
        if not confirm_stopped:
            raise ValueError("verify the bill and process exit, then use --confirm-stopped")
        typer.echo(json.dumps(reconcile(name, reservation, charged), indent=2))


@app.command("verify")
def verify_evidence(run_dir: Path, regrade: Path | None = None, parent: Path | None = None):
    """Check a sealed experiment and optionally its regrade offline."""
    from .evidence import verify
    from .storage import fingerprint

    with errors():
        m, _, grades = verify(run_dir, regrade)
        if parent:
            from .recovery import verify_parent

            verify_parent(parent, run_dir)
        typer.echo(
            json.dumps(
                dict(
                    manifest_sha256=fingerprint(m),
                    verified=len(grades),
                    regrade_verified=regrade is not None,
                    **({"parent_verified": True} if parent else {}),
                    identities=m["identities"],
                ),
                indent=2,
            )
        )


@app.command("fetch-tokenizer")
def fetch_tokenizer():
    """Download and verify the official DeepSeek V4 tokenizer data once."""
    from .token_count import fetch

    with errors():
        typer.echo(fetch())


@app.command("plan")
def preview(config: Path):
    """Validate a YAML matrix without starting any agents."""
    with errors():
        exp = load(config)
        typer.echo(json.dumps({"slots": len(plan(exp)), "experiment": exp.model_dump()}, indent=2))


def show(root: Path, summary: dict):
    for agent, row in summary["agents"].items():
        typer.echo(f"{agent}: pass={row['passed']} fail={row['failed']} unknown={row['unknown']}")
    typer.echo(f"Report: {root / 'report.html'}")
    if any(row["unknown"] for row in summary["agents"].values()):
        raise typer.Exit(2)


@app.command()
def run(
    config: Path,
    out: Path = Path("runs"),
    live: bool = typer.Option(False, "--live"),
    fail_on_failure: bool = False,
    allow_command: bool = typer.Option(
        False, "--allow-command", help="Trust external executable, plugin or HTTP endpoint."
    ),
    jobs: int | None = typer.Option(None, min=1, max=32),
    shard: str = "1/1",
    isolate_usage: bool = typer.Option(
        False,
        "--isolate-usage",
        help="Hold the maximum charge for missing usage and let independent trials use remaining capacity.",
    ),
):
    """Execute a new matrix. Unknown results exit 2. Use --fail-on-failure for CI."""
    with errors():
        exp = load(config)
        if jobs:
            exp = exp.model_copy(update={"jobs": jobs})
        index, count = map(int, shard.split("/"))
        typer.echo(f"Running {len(plan(exp))} trials · {exp.name}")
        root = execute(
            exp,
            out,
            live=live,
            allow_command=allow_command,
            shard=(index, count),
            isolate_usage=isolate_usage,
        )
        if count > 1:
            typer.echo(f"Shard {shard}: {root}")
            return
        summary = render(root)
        if any(r["unknown"] for r in summary["agents"].values()):
            typer.echo(f"Inspect missing trials: atlaseval resume {root}")
        show(root, summary)
        if fail_on_failure and any(r["failed"] for r in summary["agents"].values()):
            raise typer.Exit(1)


@app.command("recover")
def recover_checkpoint(run_dir: Path, trust_local: bool = typer.Option(False, "--trust-local")):
    """Seal a stopped local checkpoint. Finish outstanding grades without calling agents."""
    from .checkpoint import recover

    with errors():
        result = recover(run_dir, trust_local=trust_local)
        render(result)
        typer.echo(f"Checkpoint: {result}")


@app.command("resume")
def continue_run(
    run_dir: Path,
    execute_plan: bool = typer.Option(
        False, "--execute", help="Run the selected slots in a new child directory."
    ),
    retry_interrupted: bool = typer.Option(
        False,
        "--retry-interrupted",
        help="Include interrupted infrastructure attempts. Check external effects first.",
    ),
    allow_engine_change: bool = typer.Option(
        False,
        "--allow-engine-change",
        help="Acknowledge a changed AtlasEval engine, recorded in provenance.",
    ),
    live: bool = typer.Option(False, "--live"),
    allow_command: bool = typer.Option(False, "--allow-command"),
):
    """Preview missing work offline. Execution requires --execute and the original authorizations."""
    from . import recovery

    with errors():
        opts = dict(retry_interrupted=retry_interrupted, allow_engine_change=allow_engine_change)
        if not execute_plan:
            typer.echo(json.dumps(recovery.inspect(run_dir, **opts).info, indent=2))
            return
        child = recovery.resume(run_dir, live=live, allow_command=allow_command, **opts)
        show(child, render(child))


@app.command()
def evaluate(
    config: Path,
    out: Path = Path("runs"),
    live: bool = typer.Option(False, "--live"),
    allow_command: bool = typer.Option(False, "--allow-command"),
    reviewer: Path | None = typer.Option(
        None, help="Also request a paid review from this trusted config."
    ),
    fail_on_regression: bool = False,
):
    """Run a paired study, regrade, diagnose and export the review handoff."""
    from .pipeline import evaluate as pipeline

    with errors():
        root, summary = pipeline(
            load(config), out, live=live, allow_command=allow_command, reviewer=reviewer
        )
        typer.echo(f"Evaluation: {root / 'index.html'}")
        for decision in summary["decisions"]:
            typer.echo(f"{decision['candidate']} vs {decision['baseline']} · {decision['state']}")
        if summary["unknown"]:
            raise typer.Exit(2)
        if fail_on_regression and any(
            d["regressions"] or d["state"] == "write_violation" for d in summary["decisions"]
        ):
            raise typer.Exit(1)


@app.command()
def report(run_dir: Path):
    """Regenerate the original report from recorded grades only."""
    with errors():
        show(run_dir, render(run_dir))


@app.command()
def study(run_dir: Path, regrade: Path | None = None):
    """Analyze a predeclared paired study offline. Optionally verify a full regrade."""
    from .study import publish

    with errors():
        dest = publish(run_dir, regrade)
        typer.echo(f"Study: {dest / 'report.html'}")
        summary = read_json(dest / "summary.json")
        for item in summary["decisions"]:
            typer.echo(f"{item['candidate']} vs {item['baseline']} · {item['state']}")
        if any(r["unknown"] for r in summary["splits"]["all"].values()):
            raise typer.Exit(2)


@app.command("diagnose")
def diagnose(run_dir: Path, regrade: Path | None = None, out: Path | None = None):
    """Check sealed evidence and explain observed failures offline. No agent calls."""
    from .diagnosis import publish

    with errors():
        dest, stats = publish(run_dir, regrade, out)
        typer.echo(f"Diagnosis: {dest / 'report.html'}")
        typer.echo(json.dumps(stats, sort_keys=True))
        if stats["verdicts"].get("unknown"):
            raise typer.Exit(2)


@app.command("trace")
def trace_command(
    run_dir: Path,
    regrade: Path | None = None,
    out: Path | None = None,
    legacy: bool = typer.Option(False, "--legacy", help="Allow unsealed schema 1/2 archives."),
):
    """Verify and project a run into a private, offline AgentTrace viewer and JSONL."""
    from .agent_trace import publish

    with errors():
        dest, summary = publish(run_dir, regrade, out, legacy=legacy)
        typer.echo(f"AgentTrace: {dest / 'report.html'}")
        typer.echo(json.dumps(summary, sort_keys=True))
        if summary["verdicts"].get("unknown"):
            raise typer.Exit(2)


@app.command("replay")
def replay_command(
    run_dir: Path,
    trial: str | None = None,
    out: Path | None = None,
    clean: bool = typer.Option(False, "--clean", help="Remove all interventions."),
    inject: list[str] | None = typer.Option(
        None, "--inject", help="Replace all rules with TARGET:EFFECT[:AT]. Repeat to combine."
    ),
):
    """Re-execute a sealed offline lab run or trial into an independent directory."""
    from .replay import parse_rule, replay

    with errors():
        dest, summary = replay(
            run_dir, out=out, trial=trial, clean=clean, inject=[parse_rule(s) for s in inject or []]
        )
        typer.echo(f"Replay: {dest / summary['viewer']}")
        typer.echo(f"{summary['mode']} · {summary['same']}/{summary['trials']} matched")
        if summary["unknown"]:
            raise typer.Exit(2)
        if summary["mode"] == "exact" and summary["same"] != summary["trials"]:
            raise typer.Exit(1)


@app.command("knowledge")
def knowledge_command(
    run_dir: Path,
    regrade: Path | None = None,
    out: Path | None = None,
    legacy: bool = typer.Option(
        False, "--legacy", help="Explicitly allow unsealed schema 1/2 evidence."
    ),
    anonymous: bool = typer.Option(
        False, "--anonymous", help="Replace experiment, agent, problem and task labels."
    ),
):
    """Export a capability profile, process analysis, fairness checks and knowledge offline."""
    from .knowledge import publish

    with errors():
        dest, summary = publish(run_dir, regrade, out, legacy=legacy, anonymous=anonymous)
        typer.echo(f"Knowledge: {dest / 'report.html'}")
        typer.echo(json.dumps(summary["counts"], sort_keys=True))
        if summary["unknown"]:
            raise typer.Exit(2)


@app.command("verify-knowledge")
def verify_knowledge(
    run_dir: Path,
    folder: Path,
    regrade: Path | None = None,
    legacy: bool = typer.Option(False, "--legacy"),
):
    """Rebuild an exported knowledge directory in memory and validate every file."""
    from .knowledge import verify_export

    with errors():
        summary = verify_export(run_dir, folder, regrade, legacy=legacy)
        typer.echo(
            f"Verified knowledge · {summary['trials']} trials · {summary['evidence_sha256']}"
        )


@app.command("review")
def review(
    run_dir: Path,
    config: Path | None = None,
    response: Path | None = None,
    live: bool = False,
):
    """Export anonymized evidence, import --response, or request one --live review."""
    from .review import run_review

    with errors():
        dest = run_review(run_dir, config=config, live=live, response=response)
        typer.echo(f"Review: {dest}")


@app.command("regrade")
def rescore(
    run_dir: Path,
    trust_local: bool = typer.Option(
        False,
        "--trust-local",
        help="Run trusted calibration files on this host. Never use for downloads.",
    ),
):
    """Append a fresh revision without calling agents. Uses Docker by default."""
    with errors():
        dest = regrade(run_dir, trust_local=trust_local)
        show(dest, render(run_dir, dest))


@app.command("inspect-atlas")
def inspect_atlas(source: Path, output: Path | None = None):
    """Project a local Atlas session.json or observability-cases.json to safe metrics."""
    with errors():
        data = read_json(source)
        result = (
            project(data).model_dump()
            if data.get("mode") == "main_driven"
            else context_summary(data)
        )
        if output:
            if output.exists():
                raise ValueError("output already exists")
            write_json(output, result)
        else:
            typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("check-backends")
def check_backends(
    config: Path,
    probe_docker: bool = False,
    probe_agents: bool = False,
    probe_exports: bool = False,
    allow_command: bool = typer.Option(False, "--allow-command"),
):
    """Check required binaries and Harbor's agent routing without calling models."""
    import shutil
    import tempfile

    from .adapters import atlas, harbor
    from .ports import InfrastructureError, Request
    from .tasks import prepare

    with errors():
        exp = load(config)
        from . import sources

        trees = {}
        if any(a.source for a in exp.agents):
            trees, identities = sources.prepare(exp, allow_command)
            for name in trees:
                typer.echo(f"{name} · {identities[name]['source']['commit']}")
            if probe_exports:
                raise ValueError("export probe only supports the installed Atlas version")
        required = set()
        for agent in exp.agents:
            if agent.backend in ("harbor", "atlas") and not agent.source:
                required.add(os.getenv(agent.backend.upper() + "_BIN", agent.backend))
        if exp.verifier == "docker":
            required.add("docker")
        missing = [exe for exe in sorted(required) if not shutil.which(exe)]
        if missing:
            raise ValueError("missing executables: " + ", ".join(missing))
        if probe_exports:
            losses = atlas.probe_exports(exp)
            if losses:
                typer.echo(json.dumps(losses, sort_keys=True))
                raise ValueError(
                    "Atlas export lost inputs or targets in " + str(len(losses)) + " tasks"
                )
            typer.echo(f"Atlas paths OK ({len(exp.tasks)} tasks)")
        for agent in exp.agents:
            if agent.backend != "harbor" and agent.kind != "atlas":
                continue
            with tempfile.TemporaryDirectory() as tmp:
                scratch = Path(tmp)
                workspace = scratch / "seed"
                task = prepare(exp.tasks[0], workspace, exp.cases)
                req = Request(
                    agent,
                    task.prompt,
                    workspace,
                    scratch,
                    exp.timeout_seconds,
                    exp.model,
                    source_root=trees[agent.name].export(scratch / "source")
                    if agent.source
                    else None,
                    write_paths=tuple(task.allowed),
                    new_paths=tuple(n for n in task.allowed if not (workspace / n).exists()),
                )
                try:
                    if agent.kind == "atlas":
                        code, data = atlas.host_call(
                            req, scratch / "runs", dict(os.environ), check=True
                        )
                        if code:
                            raise ValueError("check ATLAS_PYTHON, Atlas revision and dependencies")
                        result = json.loads(data)
                        if result["status"] != "READY":
                            raise ValueError("Atlas preflight: " + str(result["blocking_failures"]))
                        typer.echo("Atlas host preflight OK (placeholder credentials)")
                        continue
                    if probe_agents and agent.live:
                        from dataclasses import replace

                        from .domain import Execution
                        from .gateway import Ledger, Meter, serve

                        cfg = exp.gateway.model_copy(update={"provider": "offline"})
                        with serve(
                            Meter(Ledger(cfg), agent, exp.model, exp.timeout_seconds)
                        ) as meter:
                            probe = replace(
                                req,
                                prompt="Reply only OK. Do not use tools or modify files.",
                                base_url=meter.url,
                                token=meter.key,
                            )
                            response = harbor.run(probe)
                            if response.status != Execution.COMPLETED or not meter.returned:
                                raise ValueError(
                                    f"{agent.name}: offline routing failed. {response.note}"
                                )
                            typer.echo(
                                f"{agent.name} {response.telemetry.version}: {meter.counts['model']} mock requests OK"
                            )
                        continue
                    harbor.run(req, dry_run=True)
                except InfrastructureError as exc:
                    raise ValueError(f"{agent.name}: {exc}") from exc
                typer.echo(f"{agent.name}: Harbor dry-run OK")
        if probe_docker:
            from .execution import probe_docker as probe

            probe(exp)
            typer.echo("Docker routing check OK")
        typer.echo("Local prerequisites OK. No model, API key or sandbox service tested.")


@app.command()
def combine(parts: list[Path], out: Path = Path("runs")):
    """Check and merge all shards into one scored experiment."""
    from .experiments import combine as merge

    with errors():
        target = merge(parts, out)
        show(target, render(target))


@app.command()
def compare(
    baseline: Path, candidate: Path, max_drop: float | None = typer.Option(None, min=0, max=1)
):
    """Show candidate minus baseline. Exit 1 for pass@1 drops above --max-drop."""
    from .experiments import compare as diff

    with errors():
        delta = diff(baseline, candidate)
        typer.echo(json.dumps(delta, indent=2))
        if max_drop is not None and any(d["pass_at_1"] < -max_drop - 1e-12 for d in delta.values()):
            raise typer.Exit(1)


@app.command()
def history(root: Path = Path("runs")):
    """List experiment identities and score summaries."""
    from .experiments import history as scan

    with errors():
        for row in scan(root):
            result = row.pop("summary")
            row["pass_at_1"] = (
                {k: s["pass_at_1"] for k, s in result["agents"].items()} if result else None
            )
            typer.echo(json.dumps(row, ensure_ascii=False))


@app.command()
def dashboard(root: Path = Path("runs")):
    """Create an offline interactive dashboard, with relative links to reports."""
    from .dashboard import build

    with errors():
        typer.echo(build(root))


@app.command("inspect-harbor")
def inspect_harbor(source: Path, output: Path | None = None):
    """Inspect a local Harbor job or trial. Preserve upstream rewards as external evidence."""
    from .adapters.harbor import inspect_trials

    with errors():
        data = inspect_trials(source)
        if output:
            if output.exists():
                raise ValueError("output already exists")
            write_json(output, data)
        else:
            typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


@app.command()
def catalog():
    """List supported backends and bundled tasks without loading plugins."""
    from importlib.metadata import entry_points

    from .atlasbench import SIZES
    from .tasks import ROOT

    typer.echo(
        json.dumps(
            {
                "builtins": [
                    "reference",
                    "partial",
                    "noop",
                    "atlas",
                    "atlas-offline",
                    "qwen",
                    "kimi",
                    "harbor-nop",
                    "command",
                    "http",
                    "chat",
                    "lab",
                ],
                "plugins": sorted(e.name for e in entry_points(group="atlaseval.backends")),
                "tasks": sorted(p.parent.name for p in ROOT.glob("*/task.yaml")),
                "suites": SIZES,
            },
            indent=2,
        )
    )
