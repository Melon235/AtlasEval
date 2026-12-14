"""Project CLI for the disposable MCP fixture and independent verifier."""

import json
from functools import wraps
from pathlib import Path

import typer

from .protocol import DEFAULT_HOST, DEFAULT_IP


def guarded(fn):
    """Keep arbitrary downstream exception messages out of CLI logs."""

    @wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except typer.Exit:
            raise
        except ImportError:
            typer.echo("Missing MCP dependencies. See docs/mcp-acceptance.md.", err=True)
        except Exception as exc:
            reason = type(exc).__name__
            if type(exc) is ValueError and str(exc).startswith(
                (
                    "MCP ",
                    "invalid or stale service receipt",
                    "different receipt public key",
                    "different evidence seal",
                    "unexpected or missing file",
                    "expected a regular MCP evidence file",
                    "fixture already used",
                )
            ):
                reason = str(exc)
            typer.echo(f"MCP command failed ({reason})", err=True)
        raise typer.Exit(2)

    return call


def commands():
    group = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)

    def emit(value):
        typer.echo(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False, sort_keys=True))

    @group.command("init")
    @guarded
    def init(root: Path, host: str = DEFAULT_HOST, address: str = DEFAULT_IP, port: int = 8443):
        """Create separate, private service/client bundles for a single test."""
        from .provision import initialize

        emit(initialize(root, host=host, address=address, port=port))

    @group.command("serve")
    @guarded
    def serve_fixture(keys: Path, state: Path = typer.Option(...), restart_once: bool = False):
        """Run a private HTTPS test fixture. Use only in an isolated lab."""
        from .service import serve

        serve(keys.resolve(), state.resolve(), restart_once=restart_once)

    @group.command("reference")
    @guarded
    def reference(managed_proxy: bool = False):
        """Send a fixed, anonymous query to Microsoft Learn and return only metadata."""
        import asyncio

        from .reference import check

        result = asyncio.run(check(managed_proxy=managed_proxy))
        emit(result)
        if not result["passed"]:
            raise typer.Exit(1)

    @group.command("live-check")
    @guarded
    def live_check():
        """Read the existing budget and check prerequisites without sending a model request."""
        from .live import preflight

        status = preflight()
        emit(status)
        if not status["ready"]:
            raise typer.Exit(2)

    @group.command("run")
    @guarded
    def run(
        keys: Path,
        out: Path = typer.Option(...),
        samples: int = typer.Option(100, min=100, max=150),
        concurrency: int = typer.Option(5, min=2, max=10),
        deepseek: bool = False,
        simulate_provider: bool = False,
        host_meter: bool = typer.Option(False, hidden=True),
    ):
        """Run P0-P5 only against this suite's signed disposable fixture."""
        from .suite import execute

        report = execute(
            keys.resolve(),
            out,
            samples=samples,
            concurrency=concurrency,
            deepseek=deepseek,
            simulate_provider=simulate_provider,
            host_meter=host_meter,
        )
        emit(report)
        if not report["passed"]:
            raise typer.Exit(1)

    @group.command("verify")
    @guarded
    def verify_report(
        out: Path,
        key: str | None = None,
        expected_sha256: str | None = None,
        require_live: bool = False,
    ):
        """Recompute scores and verify the seal. Supply the original public key for trust."""
        from .report import verify

        if require_live and (key is None or expected_sha256 is None):
            raise ValueError("MCP live verification requires --key and --expected-sha256")
        value = verify(out, key=key, expected=expected_sha256)
        emit(value)
        if require_live and not value["live_verified"]:
            typer.echo("No passing live DeepSeek run in this report.", err=True)
            raise typer.Exit(1)
        if not value["passed"]:
            raise typer.Exit(1)

    @group.command("aggregate")
    @guarded
    def aggregate_runs(root: Path, expected_sha256: str | None = None):
        """Re-grade all runs of the same build and pool their individual timing samples."""
        from .aggregate import aggregate

        result = aggregate(root, expected=expected_sha256)
        emit(result)
        if not result["passed"]:
            raise typer.Exit(1)

    @group.command("score")
    @guarded
    def score_report(
        client: Path, service: Path, key: str = typer.Option(...), out: Path = typer.Option(...)
    ):
        """Grade a client evidence envelope and an independent service receipt."""
        from .protocol import read
        from .report import publish

        summary = publish(out, read(client), read(service), key=key)
        emit(summary)
        if not summary["passed"]:
            raise typer.Exit(1)

    return group
