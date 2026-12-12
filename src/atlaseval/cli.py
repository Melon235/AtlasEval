"""AtlasEval command line."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import typer
import yaml
from pydantic import ValidationError

from .adapters.atlas import project
from .domain import Experiment
from .engine import execute, plan, regrade
from .metrics import context_summary
from .report import render
from .storage import read_json, write_json
from .tasks import path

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


def load(config: Path) -> Experiment:
    exp = Experiment.model_validate(yaml.safe_load(config.read_text()))
    for name in exp.tasks:
        base = path(name)
        if not (base / "task.yaml").exists() or (
            name.endswith("-noise") and not (base / "noise").is_dir()
        ):
            raise ValueError("unsupported benchmark: " + name)
    return exp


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
):
    """Execute a new matrix. Unknown results exit 2. Use --fail-on-failure for CI."""
    with errors():
        exp = load(config)
        if exp.agents[0].live and not (live and os.getenv("DEEPSEEK_API_KEY")):
            raise ValueError("missing --live or DEEPSEEK_API_KEY")
        typer.echo(f"Running {len(plan(exp))} trials · {exp.name}")
        root = execute(exp, out, live=live)
        summary = render(root)
        show(root, summary)
        if fail_on_failure and any(r["failed"] for r in summary["agents"].values()):
            raise typer.Exit(1)


@app.command()
def report(run_dir: Path):
    """Regenerate the original report from recorded grades only."""
    with errors():
        show(run_dir, render(run_dir))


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
def check_backends(config: Path):
    """Check required binaries and Harbor's agent routing without calling models."""
    import shutil
    import tempfile

    from .adapters import harbor
    from .ports import InfrastructureError, Request
    from .tasks import prepare

    with errors():
        exp = load(config)
        required = set()
        for agent in exp.agents:
            if agent.backend in ("harbor", "atlas"):
                required.add(os.getenv(agent.backend.upper() + "_BIN", agent.backend))
        if exp.verifier == "docker":
            required.add("docker")
        missing = [exe for exe in sorted(required) if not shutil.which(exe)]
        if missing:
            raise ValueError("missing executables: " + ", ".join(missing))
        for agent in exp.agents:
            if agent.backend != "harbor":
                continue
            with tempfile.TemporaryDirectory() as tmp:
                scratch = Path(tmp)
                workspace = scratch / "seed"
                task = prepare(exp.tasks[0], workspace)
                req = Request(
                    agent, task.prompt, workspace, scratch, exp.timeout_seconds, exp.model
                )
                try:
                    harbor.run(req, dry_run=True)
                except InfrastructureError as exc:
                    raise ValueError(f"{agent.name}: {exc}") from exc
                typer.echo(f"{agent.name}: Harbor dry-run OK")
        typer.echo("Local prerequisites OK. No model, API key or sandbox service tested.")
