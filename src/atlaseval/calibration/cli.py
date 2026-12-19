"""Blind review workflow. Only model --execute can call a provider."""

from pathlib import Path
from typing import Annotated

import typer

from ..external.cli import echo

Output = Annotated[Path | None, typer.Option("--out", help="Create a new output directory.")]
Verify = Annotated[
    Path | None, typer.Option("--verify", help="Rebuild and compare an existing directory.")
]
Pin = Annotated[
    str | None, typer.Option("--summary-sha256", help="Expected output digest with --verify.")
]


def commands(errors):
    app = typer.Typer(
        no_args_is_help=True,
        help="Audit judge coverage, freeze review materials and run optional isolated model checks.",
    )

    @app.command("audit")
    def audit_report(
        report: Path,
        run: Path | None = typer.Option(None, help="Sealed experiment or SWE-bench campaign."),
        excerpt: bool = False,
        judge_sha256: str | None = None,
        pack: Path | None = None,
        source: Path | None = None,
        campaign: Path | None = None,
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Verify a judge directory and report missing populations and conflicting targets."""
        from . import audit

        with errors():
            echo(
                audit.run(
                    report,
                    root=run,
                    excerpt=excerpt,
                    expected=judge_sha256,
                    pack=pack,
                    source=source,
                    campaign=campaign,
                    out=out,
                    verify=verify,
                    summary_sha256=summary_sha256,
                )
            )

    @app.command("propose")
    def propose_case(
        run: Path,
        trial: str = typer.Option(...),
        template: str = typer.Option(..., help="protected_input, empty_body or source_mismatch"),
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Extract a metadata-only review candidate for a failed sealed trial."""
        from . import regression

        with errors():
            echo(
                regression.propose(
                    run, trial, template, out=out, verify=verify, summary_sha256=summary_sha256
                )
            )

    @app.command("regress")
    def regress(
        run: Path | None = None,
        candidate: list[Path] = typer.Option(
            None, help="Reviewed candidate directory. Repeat to combine."
        ),
        approval: list[Path] = typer.Option(
            None, help="Completed approval JSON outside that directory."
        ),
        observations: Path | None = None,
        require_pass: bool = False,
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Run built-in or reviewed controls. Optionally evaluate separate observations."""
        from . import regression

        with errors():
            if require_pass and not observations:
                raise ValueError("--require-pass needs --observations")
            result = regression.run(
                root=run,
                candidates=candidate,
                approvals=approval,
                observations=observations,
                out=out,
                verify=verify,
                summary_sha256=summary_sha256,
            )
            echo(result)
            if not result["all_matched"] or (
                require_pass
                and result["observed_outcomes"].get("pass", 0) != result["observations"]
            ):
                raise typer.Exit(1)

    @app.command("pilot")
    def pilot_review(out: Output = None, verify: Verify = None, summary_sha256: Pin = None):
        """Create the 24-example development dataset and a simulation-only review report."""
        from . import pilot

        with errors():
            echo(pilot.run(out=out, verify=verify, summary_sha256=summary_sha256))

    @app.command("dataset")
    def inspect_dataset(
        dataset_file: Path,
        previous: Path | None = None,
        results: Path | None = None,
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Check lineage, holdout isolation, duplicates and optional declared performance."""
        from . import dataset

        with errors():
            info = dataset.run(
                dataset_file,
                previous=previous,
                results=results,
                out=out,
                verify=verify,
                summary_sha256=summary_sha256,
            )
            echo(info)
            if not info["eligible"]:
                raise typer.Exit(1)

    @app.command("keygen")
    def generate_key(
        out: Path = typer.Option(..., help="Private, local directory for one reviewer."),
    ):
        """Create a local reviewer key. Only public.json may be shared."""
        from . import ballots

        with errors():
            echo(ballots.keygen(out))

    @app.command("assign")
    def assign(
        dataset_file: Path,
        rubric: Path = typer.Option(...),
        first: Path = typer.Option(...),
        second: Path = typer.Option(...),
        arbiter: Path = typer.Option(...),
        previous: Path | None = None,
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Freeze a rubric and distinct public keys. Produce separate blind packets."""
        from . import panel

        with errors():
            echo(
                panel.assign(
                    dataset_file,
                    rubric,
                    first,
                    second,
                    arbiter,
                    previous=previous,
                    out=out,
                    verify=verify,
                    summary_sha256=summary_sha256,
                )
            )

    @app.command("sign")
    def sign_votes(
        packet: Path,
        answers: Path,
        private_key: Path = typer.Option(..., help="Path to your local reviewer.key."),
        out: Path = typer.Option(..., help="New signed JSON file."),
    ):
        """Sign a completed local ballot after checking material, scope and references."""
        from . import ballots

        with errors():
            echo(ballots.sign(packet, answers, private_key, out))

    @app.command("tally")
    def tally(
        dataset_file: Path,
        assignments: Path,
        previous: Path | None = None,
        ballot: list[Path] = typer.Option(
            None, help="Signed first/second ballot. Repeat for each file."
        ),
        arbitration: list[Path] = typer.Option(
            None, help="Signed third-party resolution. Repeatable."
        ),
        prediction: list[Path] = typer.Option(
            None, help="Declared model votes on a separate model packet."
        ),
        panel_sha256: str | None = None,
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Rebuild assignments, check signatures, tally and export blind disputes."""
        from . import panel

        with errors():
            echo(
                panel.collect(
                    dataset_file,
                    assignments,
                    previous=previous,
                    initial=ballot or (),
                    arbitration=arbitration or (),
                    predictions=prediction or (),
                    panel_sha256=panel_sha256,
                    out=out,
                    verify=verify,
                    summary_sha256=summary_sha256,
                )
            )

    register_session(app, errors)
    return app


def register_session(app, errors):
    @app.command("prepare")
    def prepare(
        out: Path = typer.Option(...),
        dataset: Path | None = None,
        rubric: Path | None = None,
        previous: Path | None = None,
    ):
        """Start a new study with no votes or model calls. Default to 24 pilot cases."""
        from . import session

        with errors():
            echo(session.prepare(out, dataset, rubric, previous))

    @app.command("dispatch")
    def dispatch(
        root: Path,
        study_sha256: str | None = typer.Option(None, help="The study_sha256 printed by prepare."),
        verify: bool = False,
    ):
        """Create separate offline ZIPs from public/{first,second,arbiter}.json. Never send."""
        from . import session

        with errors():
            echo(session.dispatch(root, expected=study_sha256, verify=verify))

    @app.command("model")
    def model(
        root: Path,
        config: Path = typer.Option(..., help="Local llama.cpp or DeepSeek Flash JSON profile."),
        server: Path | None = typer.Option(None, help="Trusted local llama-server executable."),
        weights: Path | None = typer.Option(None, help="Trusted local GGUF file."),
        study_sha256: str | None = None,
        execute: bool = typer.Option(
            False, "--execute", help="Explicitly run inference after preflight."
        ),
        plan_sha256: str | None = None,
        allow_upload: bool = typer.Option(
            False, "--allow-upload", help="Allow sending blind evidence to DeepSeek."
        ),
        max_cost_cny: float | None = typer.Option(None, min=0),
        out: Output = None,
    ):
        """Default to read-only preflight. Executing requires a matching plan digest."""
        from . import judging

        with errors():
            info = judging.run(
                root,
                config,
                expected=study_sha256,
                server=server,
                weights=weights,
                execute=execute,
                plan_sha256=plan_sha256,
                allow_upload=allow_upload,
                max_cost_cny=max_cost_cny,
                out=out,
            )
            echo(info)
            if not info.get("ready", True):
                raise typer.Exit(1)

    @app.command("verify-model")
    def verify_model(
        root: Path,
        run: Path,
        summary_sha256: str = typer.Option(...),
        study_sha256: str | None = None,
    ):
        """Rebuild and verify isolated model receipts offline without calling a provider."""
        from . import judging, session

        with errors():
            info = judging.verify(session.load(root, study_sha256), run, summary_sha256)
            info.pop("ballots")
            echo(info)

    @app.command("collect")
    def collect(
        root: Path,
        study_sha256: str | None = None,
        panel_sha256: str | None = None,
        model_run: Path | None = None,
        model_sha256: str | None = None,
        require_complete: bool = typer.Option(
            False,
            "--require-complete",
            help="Exit 1 if initial reviews or arbitration are pending.",
        ),
        out: Output = None,
        verify: Verify = None,
        summary_sha256: Pin = None,
    ):
        """Check signed inboxes and optional pinned model results. Output new progress or verify."""
        from . import session

        with errors():
            info = session.collect(
                root,
                expected=study_sha256,
                panel_sha256=panel_sha256,
                model_run=model_run,
                model_sha256=model_sha256,
                out=out,
                verify=verify,
                summary_sha256=summary_sha256,
            )
            echo(info)
            if require_complete and not info["collection_complete"]:
                raise typer.Exit(1)
