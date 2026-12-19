"""Offline, non-networked office runs, client streams and immutable rescoring."""

import sys
from pathlib import Path

import typer

from ..external.cli import echo
from ..external.protocol import regular
from . import harness, run


def commands(errors):
    app = typer.Typer(
        no_args_is_help=True, help="Evaluate reimbursement workflows in a local synthetic office."
    )

    @app.command("run")
    def matrix(out: Path = typer.Option(...), rubric: Path | None = None):
        """Run the two-protocol control matrix and the independent A03 regressions."""
        with errors():
            info = run.run(out, rubric=rubric)
            echo(info)
            if not info["checks_passed"]:
                raise typer.Exit(1)

    @app.command("play")
    def client(
        scenario: str = typer.Option(
            ..., "--case", help="approved, clarify, denied, cancelled, repeat or lost_write."
        ),
        adapter: str = typer.Option(..., help="jsonrpc or chat"),
        out: Path = typer.Option(...),
        script: Path | None = typer.Option(
            None, help="Offline JSONL requests. Omit for interactive JSON lines."
        ),
        rubric: Path | None = None,
        original: str | None = typer.Option(
            None, help="Optional previous label: pass, fail or unknown."
        ),
        no_state: bool = typer.Option(
            False, "--no-state", help="Model a client without independent final state."
        ),
        require_success: bool = typer.Option(False, "--require-success"),
    ):
        """Feed one client session. Only known simulated tools are accepted."""
        with errors():
            spec = harness.ClientSpec(
                scenario=scenario,
                adapter=adapter,
                capture="no_state" if no_state else "full",
                original=original,
            )
            if script is not None:
                lines = regular(script, 4 * 1024**2).splitlines()
                info = run.run(out, rubric=rubric, client=spec, lines=lines)
                echo(info)
            else:
                lines = iter(lambda: sys.stdin.buffer.readline(65537), b"")
                info = run.run(out, rubric=rubric, client=spec, lines=lines, send=harness.send_line)
                harness.send_line({"evaluation": info})
            if require_success and info["end_to_end"] != "pass":
                raise typer.Exit(1)

    @app.command("verify")
    def verify(root: Path, summary_sha256: str | None = None):
        """Replay original calls in fresh databases and compare every file."""
        with errors():
            info = run.verify(root, summary_sha256)
            echo(info)
            if not info.get("checks_passed", True):
                raise typer.Exit(1)

    @app.command("regrade")
    def regrade(
        root: Path,
        rubric: Path = typer.Option(...),
        source_sha256: str | None = None,
        out: Path | None = None,
        verify: Path | None = None,
        summary_sha256: str | None = None,
    ):
        """Rescore soft criteria only. Preserve the original outcome, evidence and weights."""
        with errors():
            echo(
                run.regrade(
                    root,
                    rubric,
                    expected=source_sha256,
                    out=out,
                    verify=verify,
                    summary_sha256=summary_sha256,
                )
            )

    return app
