"""Adapters receive only the public workspace and instruction."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .domain import Agent, Execution, Fault, Span, Telemetry


@dataclass(frozen=True)
class Request:
    agent: Agent
    prompt: str
    workspace: Path
    scratch: Path
    timeout: int
    model: str | None
    task_id: str = ""
    base_url: str | None = None
    token: str | None = field(default=None, repr=False)
    spans: list[Span] = field(default_factory=list)
    new_paths: tuple[str, ...] = ()
    key_env: str = "DEEPSEEK_API_KEY"
    source_root: Path | None = None
    write_paths: tuple[str, ...] = ()
    task_faults: list[Fault] | None = None
    client_env: dict[str, str] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Response:
    workspace: Path | None
    status: Execution = Execution.COMPLETED
    telemetry: Telemetry = Telemetry()
    note: str = ""


class Backend(Protocol):
    def __call__(self, request: Request) -> Response: ...


class Verifier(Protocol):
    def __call__(self, submission: Path, checker: Path) -> dict[str, bool]: ...


class InfrastructureError(Exception):
    """A failure of the runner or transport, not a failed solution."""


class InvalidSubmission(Exception):
    """An artifact that violates the workspace format."""
