"""Explicit CLI boundaries for offline comparisons and optional paid blind calibration."""

from pathlib import Path

import typer

from ..external.cli import echo


def register(app, errors):
    @app.command("reliability")
    def reliability(
        run_dir: Path | None = typer.Argument(
            None, help="Sealed run. Omit when importing --result."
        ),
        baseline: str | None = None,
        candidate: list[str] | None = typer.Option(
            None, "--candidate", help="Repeat for a family of contrasts."
        ),
        against: Path | None = typer.Option(
            None, help="Use candidates from this second sealed run."
        ),
        pack: Path | None = None,
        source: Path | None = None,
        config: Path | None = None,
        against_config: Path | None = None,
        result: list[str] | None = typer.Option(
            None, "--result", help="Native LABEL=PATH, repeatable."
        ),
        labels: Path | None = None,
        out: Path | None = None,
        verify: Path | None = typer.Option(None, help="Rebuild and check all files offline."),
        summary_sha256: str | None = None,
        fail_on_regression: bool = False,
        require_complete: bool = False,
    ):
        """Compare repeated trials by problem and difficulty. Check cross-version regressions."""
        from .inputs import external, internal
        from .report import publish
        from .statistics import compare

        with errors():
            other = None
            if pack or source or config or against_config or result or labels:
                if not pack or not source:
                    raise ValueError("external comparisons require --pack and --source")
                if (against_config and not against) or (against and result):
                    raise ValueError("use --against and its config only with a second campaign")
                batch = external(
                    pack, source, root=run_dir, config=config, results=result, labels=labels
                )
                if against:
                    other = external(
                        pack, source, root=against, config=against_config or config, labels=labels
                    )
            else:
                if not run_dir:
                    raise ValueError("provide a run directory or external results")
                batch = internal(run_dir)
                if against:
                    other = internal(against)
            analysis = compare(batch, baseline, candidate, other)
            info = publish(analysis, out=out, verify=verify, expected=summary_sha256)
            echo(info)
            if (
                (require_complete or fail_on_regression)
                and not info["complete"]
                or fail_on_regression
                and info["has_regression"]
            ):
                raise typer.Exit(1)

    @app.command("judge")
    def judge(
        run_dir: Path,
        pack: Path | None = None,
        source: Path | None = None,
        campaign: Path | None = typer.Option(None, help="Original SWE-bench run config."),
        out: Path | None = None,
        response: Path | None = typer.Option(None, help="Import blind votes locally."),
        verify: Path | None = typer.Option(None, help="Verify an existing calibration offline."),
        summary_sha256: str | None = None,
        config: Path | None = None,
        live: bool = False,
        allow_content: bool = typer.Option(
            False,
            help="Allow sending task prompts and submitted text files to the configured provider.",
        ),
    ):
        """Export blind tasks or calibrate pass probabilities against sealed verifier decisions."""
        from .judge import run

        with errors():
            echo(
                run(
                    run_dir,
                    out=out,
                    check=verify,
                    response=response,
                    config=config,
                    live=live,
                    allow_content=allow_content,
                    pack=pack,
                    source=source,
                    campaign=campaign,
                    expected=summary_sha256,
                )
            )
