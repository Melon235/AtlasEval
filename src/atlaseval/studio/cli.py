"""Command registration is cheap for callers of existing commands."""

import os
import re
from pathlib import Path

import typer


def register(app, errors):
    @app.command("studio")
    def studio(
        workspace: Path = typer.Option(
            Path("runs/studio"), help="Local output directory for Studio runs."
        ),
        source: list[Path] | None = typer.Option(
            None, "--source", help="Sealed native or office run. Repeat for more runs."
        ),
        library: Path | None = typer.Option(
            None, "--library", help="Allow picking existing results directly under this directory."
        ),
        export: Path | None = typer.Option(
            None, "--export", help="Write a new standalone HTML file and exit."
        ),
        port: int = typer.Option(8765, min=1024, max=65535),
        demo: bool = typer.Option(
            True, "--demo/--no-demo", help="Populate an empty workspace with offline controls."
        ),
        preview: bool = typer.Option(
            False, "--cloud-preview", help="Use the configured private CODEX_PREVIEW_HOST."
        ),
    ):
        """Open the local evaluation workbench, or export a portable HTML snapshot."""
        from ..calibration.common import separate
        from .web import Server, page
        from .workspace import Workspace

        with errors():
            sources = source or []
            ws = Workspace(workspace, sources, library)
            if export:
                separate(export, *sources, *ws.paths.values())
                if not ws.records or ws.warnings:
                    raise ValueError("export requires complete, verified sources")
                if export.suffix.lower() != ".html":
                    raise ValueError("choose a new .html file")
                html = page(ws)
                export.parent.mkdir(parents=True, exist_ok=True)
                with export.open("xb") as f:
                    f.write(html)
                typer.echo(f"Studio snapshot: {export}")
                return
            host = os.getenv("CODEX_PREVIEW_HOST", "") if preview else None
            if preview and not re.fullmatch(r"[a-z0-9-]+--preview\.chatgpt\.site", host):
                raise ValueError("configure the exact private HTTP preview hostname")
            with Server(ws, port, preview_host=host) as server:
                if demo and not ws.records and not ws.warnings:
                    typer.echo("Preparing local offline controls…")
                    ws.bootstrap()
                typer.echo(f"AtlasEval Studio · http://127.0.0.1:{server.server_port}/")
                if ws.warnings:
                    typer.echo(f"Skipped {ws.warnings} invalid or disconnected entries.", err=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    return
