"""External tasks. Only the explicit run command can execute trusted tools."""

import json
from pathlib import Path
from typing import Annotated

import typer

from ..storage import sha
from .core import ADAPTERS, adapter, artifacts, pack_id, plan, prepare, reopen
from .protocol import Options, Scope, check_files, identifier, save_new
from .swe import predictions

Results = Annotated[list[str], typer.Option("--result", help="LABEL=PATH. Repeat for each agent.")]


def echo(value):
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


def commands(errors):
    app = typer.Typer(no_args_is_help=True, help="Prepare, run and audit external benchmarks.")

    @app.command("list")
    def suites():
        """Show native runners, metrics and what binds each result to a task."""
        echo(
            [
                dict(suite=a.name, runner=a.runner, metric=a.metric, binding=a.binding)
                for a in ADAPTERS.values()
            ]
        )

    @app.command("prepare")
    def build(
        suite: str,
        source: Path,
        out: Path = typer.Option(...),
        revision: str = typer.Option(..., help="Dataset version or commit, recorded as declared."),
        split: str | None = None,
        domain: str | None = None,
        task: list[str] | None = typer.Option(
            None, "--task", help="Repeat to select multiple IDs."
        ),
        samples: int = typer.Option(1, min=1, max=100),
        fixture: bool = typer.Option(False, help="Mark synthetic input and reports as examples."),
    ):
        """Lock the source selection and export only allowed agent inputs."""
        with errors():
            scope = Scope(
                suite=suite,
                revision=revision,
                split=split or adapter(suite).default_split,
                domain=domain,
                samples=samples,
                fixture=fixture,
            )
            data = prepare(source, scope, task or [], out)
            echo(
                dict(
                    tasks=len(data.cases),
                    slots=len(data.cases) * samples,
                    manifest_sha256=pack_id(data),
                )
            )

    @app.command("predictions")
    def export(
        pack: Path,
        source: Path,
        patches: Path,
        agent: str = typer.Option(...),
        out: Path = typer.Option(...),
    ):
        """Convert one .patch per selected SWE-bench instance to native JSONL."""
        with errors():
            data = reopen(pack, source)
            predictions(data, patches, identifier(agent), out)
            echo(dict(predictions=len(data.cases), file=str(out / "predictions.jsonl")))

    @app.command("plan")
    def invocation(
        pack: Path,
        source: Path,
        agent: str = typer.Option(...),
        run_id: str = typer.Option(...),
        model: str | None = None,
        user_model: str | None = None,
        predictions: Path | None = None,
    ):
        """Print native argv only. External commands may incur charges outside AtlasEval."""
        with errors():
            data = reopen(pack, source)
            echo(plan(data, source, Options(run_id, agent, model, user_model, predictions)))

    @app.command("score")
    def score(
        pack: Path,
        source: Path,
        result: Results,
        out: Path = typer.Option(...),
        require_complete: bool = False,
    ):
        """Import native results and export audited coverage, rewards and task-level comparisons."""
        with errors():
            data = reopen(pack, source)
            report, files = artifacts(data, result)
            save_new(out, files)
            echo(
                dict(
                    complete=report["complete"],
                    agents=len(report["agents"]),
                    scores_sha256=sha(files["scores.json"]),
                    report=str(out / "report.html"),
                )
            )
            if require_complete and not report["complete"]:
                raise typer.Exit(1)

    @app.command("verify")
    def verify(
        pack: Path,
        source: Path,
        report: Path | None = None,
        result: Results | None = None,
        manifest_sha256: str | None = None,
        scores_sha256: str | None = None,
    ):
        """Rebuild a selection, optionally reimport receipts and compare every report byte."""
        with errors():
            data = reopen(pack, source, manifest_sha256)
            if (report is None) != (not result) or (scores_sha256 and not report):
                raise ValueError("supply --report together with all original --result arguments")
            summary = dict(manifest_sha256=pack_id(data), tasks=len(data.cases))
            if report:
                _, files = artifacts(data, result)
                check_files(report, files)
                digest = sha(files["scores.json"])
                if scores_sha256 and digest != scores_sha256:
                    raise ValueError("score digest differs from the pinned report")
                summary.update(scores_sha256=digest, verified_files=len(files))
            echo(summary)

    @app.command("run")
    def launch(
        pack: Path,
        source: Path,
        config: Path,
        out: Path | None = None,
        repo_root: Path | None = None,
        dry_run: bool = False,
        allow_command: bool = False,
        live: bool = False,
        manifest_sha256: str | None = None,
        require_complete: bool = False,
    ):
        """Schedule tasks, or execute inspected agents and harnesses with --allow-command."""
        from .campaign import load_campaign, schedule
        from .dispatch import run

        with errors():
            data = reopen(pack, source, manifest_sha256)
            cfg = load_campaign(config)
            if dry_run:
                echo(schedule(data, cfg))
                return
            if out is None:
                raise ValueError("provide a new --out directory")
            summary = run(
                data, source, cfg, out, repos=repo_root, live=live, allow_command=allow_command
            )
            echo(summary)
            if not summary["complete"] and (
                require_complete or summary["scored"] + summary["pending"] != summary["slots"]
            ):
                raise typer.Exit(1)

    @app.command("verify-run")
    def verify_campaign(
        pack: Path, source: Path, config: Path, run_dir: Path, seal_sha256: str | None = None
    ):
        """Recompute a run report and verify all records, predictions and plan without execution."""
        from .campaign import load_campaign
        from .dispatch import verify_run

        with errors():
            echo(verify_run(reopen(pack, source), load_campaign(config), run_dir, seal_sha256))

    return app
