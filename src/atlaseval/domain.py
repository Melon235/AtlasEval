"""Types shared across the execution, evidence and grading boundaries."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,60}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Agent(Record):
    name: Name
    kind: Literal[
        "reference", "noop", "partial", "atlas-offline", "atlas", "qwen", "kimi", "harbor-nop"
    ]
    mode: Literal["main_direct", "main_dynamic"] = "main_direct"
    version: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._-]+$")

    @property
    def live(self) -> bool:
        return self.kind in {"atlas", "qwen", "kimi"}

    @property
    def backend(self) -> str:
        if self.kind in {"qwen", "kimi", "harbor-nop"}:
            return "harbor"
        return "atlas" if self.kind.startswith("atlas") else "fixture"


class Experiment(Record):
    name: Name
    agents: list[Agent] = Field(min_length=1)
    tasks: list[Name] = Field(min_length=1)
    repetitions: int = Field(ge=1, le=100, default=1)
    seed: int = 42
    timeout_seconds: int = Field(ge=1, le=850, default=120)
    verifier: Literal["trusted", "docker"] = "docker"
    model: str | None = None

    @model_validator(mode="after")
    def check_matrix(self):
        if len(set(self.tasks)) != len(self.tasks) or len({a.name for a in self.agents}) != len(
            self.agents
        ):
            raise ValueError("duplicate task or agent name")
        if any(a.backend == "harbor" or a.live for a in self.agents) and self.verifier != "docker":
            raise ValueError("external submissions require Docker verification")
        if any(a.live for a in self.agents):
            if not all(a.live for a in self.agents) or self.model != "deepseek-chat":
                raise ValueError("live runs require deepseek-chat and no calibration agents")
        elif self.model:
            raise ValueError("model is only valid in a live run")
        for a in self.agents:
            if a.version and a.kind not in ("qwen", "kimi"):
                raise ValueError("version overrides are only available for Qwen and Kimi")
            if a.backend != "atlas" and a.mode != "main_direct":
                raise ValueError("main_dynamic is specific to Atlas")
            if a.kind == "atlas-offline" and self.tasks != ["S01"]:
                raise ValueError("scripted Atlas runs are restricted to S01")
        if "S01" in self.tasks and any(a.kind != "atlas-offline" for a in self.agents):
            raise ValueError("S01 is only for checking the Atlas CLI contract")
        return self


class Task(Record):
    id: Name
    problem: Name
    variant: Name = "clean"
    prompt: str
    allowed: list[str]
    checks: list[Name] = Field(min_length=1)
    input_digest: str
    checker_digest: str


class Slot(Record):
    id: Name
    agent: Name
    task: Name
    repeat: int


class Execution(StrEnum):
    COMPLETED = "completed"
    ERROR = "agent_error"
    TIMEOUT = "timeout"
    BUDGET = "budget_exceeded"
    INFRA = "infrastructure_error"


class Verdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


class Telemetry(Record):
    model: str | None = None
    version: str | None = None
    tokens: int | None = Field(None, ge=0)
    cost_usd: float | None = Field(None, ge=0)
    requests: int | None = Field(None, ge=0)
    tool_calls: int | None = Field(None, ge=0)
    tool_scope: str | None = None
    returned_models: list[str] | None = None
    workers_started: int | None = Field(None, ge=0)
    workers_completed: int | None = Field(None, ge=0)
    rounds: int | None = Field(None, ge=0)
    peak_workers: int | None = Field(None, ge=0)
    handoff_reads: int | None = Field(None, ge=0)
    main_peak_tokens: int | None = Field(None, ge=0)
    child_input_tokens: int | None = Field(None, ge=0)
    tools: list[str] | None = None


class Receipt(Record):
    slot: Slot
    execution: Execution
    note: str = ""
    duration_ms: int = Field(ge=0)
    telemetry: Telemetry = Telemetry()
    input_digest: str
    files: dict[str, str] | None = None


class Grade(Record):
    receipt: Receipt
    verdict: Verdict
    functional: Verdict
    checks: dict[str, bool] = Field(default_factory=dict)
    changed: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    reason: str = ""
    checker_digest: str
