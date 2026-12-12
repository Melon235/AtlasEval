"""Adapters receive only the public workspace and instruction."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .domain import Agent, Execution, Telemetry


@dataclass(frozen=True)
class Request:
    agent: Agent
    prompt: str
    workspace: Path
    scratch: Path
    timeout: int
    model: str | None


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
