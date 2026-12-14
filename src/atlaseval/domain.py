"""Types shared across the execution, evidence and grading boundaries."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,60}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Limits(Record):
    requests: int | None = Field(None, gt=0)
    tokens: int | None = Field(None, gt=0)
    cost: float | None = Field(None, gt=0)


class GatewayConfig(Record):
    provider: Literal["offline", "openai"] = "offline"
    key_env: str = Field(default="DEEPSEEK_API_KEY", pattern="^[A-Z_][A-Z_0-9]*$")
    url_env: str = Field(default="DEEPSEEK_BASE_URL", pattern="^[A-Z_][A-Z_0-9]*$")
    currency: Literal["CNY", "USD"] = "CNY"
    input_per_million: float = Field(ge=0)
    output_per_million: float = Field(ge=0)
    cached_per_million: float | None = Field(None, ge=0)
    max_output: int = Field(default=1024, gt=0)
    temperature: float | None = Field(None, ge=0, le=2)
    thinking: Literal["enabled", "disabled"] | None = None
    reasoning_effort: Literal["low", "high", "max"] | None = None
    token_estimator: Literal["bytes", "deepseek-v4"] = "bytes"
    run_cost: float | None = Field(None, gt=0)
    budget_account: Name | None = None
    context_window: int = Field(1048576, gt=0)
    bind: str = "127.0.0.1"
    docker_host: str = Field(default="host.docker.internal", pattern="^[a-zA-Z0-9.-]+$")

    @model_validator(mode="after")
    def validate_effort(self):
        if self.budget_account and self.run_cost is None:
            raise ValueError("shared budgets require a run_cost reservation")
        if self.reasoning_effort and self.thinking != "enabled":
            raise ValueError("reasoning_effort requires thinking: enabled")
        return self


FaultEffect = Literal[
    "timeout",
    "rate_limit",
    "transient",
    "lost_ack",
    "deny",
    "invalid_json",
    "fence_json",
    "drop_context",
]


class Fault(Record):
    target: Literal["model", "tool", "worker", "write", "context"]
    at: int = Field(default=1, gt=0)
    effect: FaultEffect

    @model_validator(mode="after")
    def valid_pair(self):
        if (self.effect in {"fence_json", "drop_context"}) != (self.target == "context"):
            raise ValueError("context requires fence_json or drop_context")
        if self.effect == "invalid_json" and self.target != "model":
            raise ValueError("invalid_json requires model")
        if self.effect == "lost_ack" and self.target != "write":
            raise ValueError("lost_ack requires write")
        return self


def relative(name: str):
    if (
        not name.isprintable()
        or "\\" in name
        or ":" in name
        or any(t in ("", ".", "..", ".git", "__pycache__") for t in name.split("/"))
    ):
        raise ValueError("expected a clean workspace-relative path")
    return name


class Assertion(Record):
    path: str = "answer.txt"
    op: Literal["equal", "contains", "json", "subset", "sha256", "exists", "number"] = "equal"
    expected: JsonValue = None
    tolerance: float = Field(0.0, ge=0)

    @field_validator("path")
    @classmethod
    def safe(cls, value):
        return relative(value)


class Case(Record):
    prompt: str = Field(min_length=1)
    inputs: dict[str, str] = Field(default_factory=dict)
    assertions: dict[Name, Assertion] = Field(min_length=1)
    category: Name = "custom"
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    required_evidence: list[Name] = Field(default_factory=list)

    @field_validator("inputs")
    @classmethod
    def safe(cls, value):
        for name in value:
            relative(name)
        return value


class GitSource(Record):
    """Trusted local commit. No checkout mutation or network resolution."""

    repo_env: str = Field(pattern=r"^[A-Z_][A-Z_0-9]*$")
    commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class Agent(Record):
    source: GitSource | None = None
    name: Name
    kind: Name
    command: list[str] = Field(default_factory=list)
    endpoint_env: str | None = Field(None, pattern="^[A-Z_][A-Z_0-9]*$")
    options: dict[str, JsonValue] = Field(default_factory=dict)
    limits: Limits = Limits()
    faults: list[Fault] = Field(default_factory=list)
    series: Name | None = None

    @model_validator(mode="after")
    def contract(self):
        if len({(r.target, r.at) for r in self.faults}) != len(self.faults):
            raise ValueError("duplicate fault target and position")
        for rule in self.faults:
            if (
                rule.target == "context"
                and self.kind != "lab"
                and not (
                    self.kind == "atlas"
                    and self.mode == "planned_dag"
                    and rule.effect == "fence_json"
                )
            ):
                raise ValueError("context faults require lab or Atlas PlanDAG (fence_json only)")
            if rule.effect == "invalid_json" and self.kind != "lab":
                raise ValueError("invalid_json is restricted to the offline lab")
        if self.source:
            if self.kind not in {"command", "atlas", "atlas-offline"}:
                raise ValueError("Git sources require command or Atlas")
            if self.kind == "command":
                idx = int(self.command[:1] == ["{python}"])
                if len(self.command) <= idx or not self.command[idx].startswith("{source}/"):
                    raise ValueError(
                        "Git command must run {source}/entry or {python} {source}/entry"
                    )
                relative(self.command[idx][len("{source}/") :])
        elif self.kind == "command" and any("{source}" in x for x in self.command):
            raise ValueError("missing Git source")
        if self.mode == "planned_dag" and self.kind != "atlas":
            raise ValueError("planned_dag requires the live Atlas host")
        if bool(self.command) != (self.kind == "command"):
            raise ValueError("command backend requires argv")
        if bool(self.endpoint_env) != (self.kind == "http"):
            raise ValueError("http backend requires endpoint_env")
        if self.kind in ("fixture", "harbor"):
            raise ValueError("use a named adapter, not an internal backend")
        if self.kind == "atlas":
            if self.mode == "planned_dag":
                repairs = self.options.get("planner_repairs", 0)
                hint = self.options.get("read_only_hint", False)
                turns = self.options.get("graph_coding_max_turns", 12)
                if "fixed_graph" in self.options and (
                    self.options["fixed_graph"] not in ("read_write", "read_write_review")
                    or repairs
                    or hint
                    or self.options.get("writer_read_hint", False)
                ):
                    raise ValueError(
                        "fixed_graph requires read_write or read_write_review and no planner controls"
                    )
                for option in ("graph_reader_brief", "graph_reader_elastic"):
                    if type(self.options.get(option, False)) is not bool:
                        raise ValueError(f"{option} must be boolean")
                if (
                    set(self.options)
                    - {
                        "planner_repairs",
                        "read_only_hint",
                        "writer_read_hint",
                        "graph_coding_max_turns",
                        "graph_turn_closeout",
                        "fixed_graph",
                        "graph_reader_brief",
                        "graph_reader_elastic",
                    }
                    or type(repairs) is not int
                    or repairs not in (0, 1)
                    or type(hint) is not bool
                    or type(self.options.get("writer_read_hint", False)) is not bool
                    or type(turns) is not int
                    or not 4 <= turns <= 20
                    or type(self.options.get("graph_turn_closeout", True)) is not bool
                ):
                    raise ValueError(
                        "planned_dag accepts planner_repairs 0 or 1, graph_coding_max_turns "
                        "4 to 20 and boolean read_only_hint, writer_read_hint and graph_turn_closeout"
                    )
            else:
                workers = self.options.get("workers", 2)
                if (
                    set(self.options) - {"workers"}
                    or type(workers) is not int
                    or not 1 <= workers <= 4
                ):
                    raise ValueError("Atlas supports workers from 1 to 4")
                if self.options and self.mode != "main_dynamic":
                    raise ValueError("workers requires main_dynamic")
        if (
            self.kind
            in {
                "atlas-offline",
                "qwen",
                "kimi",
                "chat",
                "noop",
                "reference",
                "partial",
                "harbor-nop",
            }
            and self.options
        ):
            raise ValueError("unsupported adapter options")
        if self.kind == "lab":
            if (
                set(self.options) - {"dedupe", "redundant", "retries", "handoffs", "readback"}
                or any(type(v) is not bool for k, v in self.options.items() if k != "retries")
                or type(self.options.get("retries", 1)) is not int
                or not 0 <= self.options.get("retries", 1) <= 10
            ):
                raise ValueError("invalid lab options")
        return self

    mode: Literal["main_direct", "main_dynamic", "planned_dag"] = "main_direct"
    version: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._-]+$")

    @property
    def live(self) -> bool:
        return self.kind in {"atlas", "qwen", "kimi"}

    @property
    def backend(self) -> str:
        if self.kind in {"qwen", "kimi", "harbor-nop"}:
            return "harbor"
        if self.kind in {"atlas", "atlas-offline"}:
            return "atlas"
        if self.kind in {"reference", "partial", "noop"}:
            return "fixture"
        return self.kind


class PairedStudy(Record):
    """Predeclare interventions and the transfer split before observing scores."""

    baseline: Name
    candidates: list[Name] = Field(min_length=1)
    holdout_tasks: list[Name]

    def check(self, agents, tasks):
        by_name = {a.name: a for a in agents}
        members = [self.baseline, *self.candidates]
        if len(set(members)) != len(members) or not set(members) <= by_name.keys():
            raise ValueError("study needs distinct known agents")
        if len(set(self.holdout_tasks)) != len(self.holdout_tasks) or not set(
            self.holdout_tasks
        ) < set(tasks):
            raise ValueError("study needs distinct holdout tasks and development tasks")
        if any(a.limits != by_name[self.baseline].limits for a in agents):
            raise ValueError("study requires equal agent limits")
        base = by_name[self.baseline]
        for name in self.candidates:
            agent = by_name[name]
            omit = {"name", "series", "options", "source"}
            if base.model_dump(exclude=omit) != agent.model_dump(exclude=omit):
                raise ValueError("candidate identity, mode or controls differ")
            if self.factor(base, agent) != "source.commit" and not self.holdout_tasks:
                raise ValueError("study needs holdout tasks for option comparisons")

    def check_split(self, problems: dict[str, str]):
        held = set(self.holdout_tasks)
        if {problems[t] for t in held} & {p for t, p in problems.items() if t not in held}:
            raise ValueError("variants of one problem cannot cross the holdout split")

    @staticmethod
    def factor(base, candidate):
        defaults = {}
        if base.mode == "planned_dag":
            defaults = {
                "planner_repairs": 0,
                "read_only_hint": False,
                "writer_read_hint": False,
                "graph_coding_max_turns": 12,
                "graph_turn_closeout": True,
                "graph_reader_brief": False,
                "graph_reader_elastic": False,
            }
        elif base.mode == "main_dynamic":
            defaults = {"workers": 2}
        elif base.kind == "lab":
            defaults = {
                "retries": 1,
                "dedupe": True,
                "redundant": False,
                "handoffs": False,
                "readback": False,
            }
        a, b = defaults | base.options, defaults | candidate.options
        changed = [
            k
            for k in a.keys() | b.keys()
            if k not in a or k not in b or type(a[k]) is not type(b[k]) or a[k] != b[k]
        ]
        if base.source != candidate.source:
            if (
                not base.source
                or not candidate.source
                or base.source.repo_env != candidate.source.repo_env
                or changed
            ):
                raise ValueError("only the commit may vary in a Git study")
            return "source.commit"
        if len(changed) != 1:
            raise ValueError("each candidate must change exactly one option")
        return changed[0]


class Experiment(Record):
    name: Name
    agents: list[Agent] = Field(min_length=1)
    tasks: list[Name] = Field(min_length=1)
    repetitions: int = Field(ge=1, le=100, default=1)
    cases: dict[Name, Case] = Field(default_factory=dict)
    gateway: GatewayConfig | None = None
    jobs: int = Field(1, ge=1, le=32)
    seed: int = 42
    timeout_seconds: int = Field(ge=1, le=850, default=120)
    verifier: Literal["trusted", "docker"] = "docker"
    model: str | None = None
    study: PairedStudy | None = None
    # Explicit per-task schedules replace the built-in reliability intervention.
    task_faults: dict[Name, list[Fault]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_matrix(self):
        if len(set(self.tasks)) != len(self.tasks) or len({a.name for a in self.agents}) != len(
            self.agents
        ):
            raise ValueError("duplicate task or agent name")
        if set(self.cases) - set(self.tasks):
            raise ValueError("unused case")
        if self.task_faults:
            if not set(self.task_faults) <= set(self.tasks) or any(
                a.kind != "lab" for a in self.agents
            ):
                raise ValueError("task_faults require known tasks and offline lab agents")
            for rules in self.task_faults.values():
                if len({(r.target, r.at) for r in rules}) != len(rules):
                    raise ValueError("duplicate task fault target and position")
        for a in self.agents:
            rules = [*a.faults, *(r for group in self.task_faults.values() for r in group)]
            if (
                a.kind == "lab"
                and any(r.target == "context" for r in rules)
                and not a.options.get("handoffs")
            ):
                raise ValueError("context faults require handoffs: true on lab agents")
        if self.study:
            self.study.check(self.agents, self.tasks)
        if (
            any(
                a.backend not in {"fixture", "lab"} and a.kind != "atlas-offline"
                for a in self.agents
            )
            and self.verifier != "docker"
            and set(self.tasks) != set(self.cases)
        ):
            raise ValueError("external submissions require Docker verification")
        if self.gateway:
            if not self.model:
                raise ValueError("gateway needs a model")
            if self.gateway.provider == "openai":
                if (
                    not self.gateway.run_cost
                    or not self.gateway.input_per_million
                    or not self.gateway.output_per_million
                ):
                    raise ValueError("real gateway requires prices and a run_cost cap")
            if any(a.live for a in self.agents) and self.gateway.provider != "openai":
                raise ValueError("live CLI requires openai provider")
        if any(a.live for a in self.agents):
            if (
                any(
                    a.backend == "fixture" or a.kind in {"atlas-offline", "lab", "harbor-nop"}
                    for a in self.agents
                )
                or not self.gateway
                or not self.model
            ):
                raise ValueError("live runs require a model, gateway and no calibration agents")
        elif self.model and not self.gateway:
            raise ValueError("model is only valid in a live run")
        for a in self.agents:
            if (a.kind in {"chat", "lab"} or a.limits != Limits() or a.faults) and not self.gateway:
                raise ValueError("metered agents require gateway")
            if self.gateway and a.kind in {
                "noop",
                "partial",
                "reference",
                "harbor-nop",
                "atlas-offline",
            }:
                raise ValueError("unmetered calibration controls cannot use a gateway")
            if a.version and a.kind not in {"qwen", "kimi"}:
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
    category: Name = "coding"
    difficulty: str = "medium"
    required_evidence: list[str] = Field(default_factory=list)
    assertions: dict[str, Assertion] = Field(default_factory=dict)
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
    sandbox_provider: str | None = None
    sandbox_network_probe: str | None = None
    sandbox_host_separation: bool | None = None
    sandbox_destroyed: bool | None = None
    plan_digest: str | None = None
    fixed_graph: Literal["read_write", "read_write_review"] | None = None
    fixed_graph_sha256: str | None = Field(None, pattern="^[a-f0-9]{64}$")
    planner_attempts: int | None = Field(None, ge=0, le=2)
    planner_hint_sent: bool | None = None
    writer_read_hint_sent: bool | None = None
    writer_read_hint_sha256: str | None = Field(None, pattern="^[a-f0-9]{64}$")
    writer_target_count: int | None = Field(None, ge=0)
    first_plan_error: (
        Literal["SCHEMA_INVALID", "EMPTY_OUTPUT", "JSON_SYNTAX_ERROR", "DUPLICATE_JSON_KEY"] | None
    ) = None
    first_plan_error_fields: list[str] | None = None
    plan_schema_valid: bool | None = None
    writer_targets_without_read: int | None = Field(None, ge=0)
    plan_execution_ok: bool | None = None
    json_handoff: (
        dict[Literal["checked", "attempted", "corrected"], Annotated[int, Field(ge=0)]] | None
    ) = None
    graph_observation: Literal["complete", "partial", "unavailable"] | None = None
    graph_rejection: (
        Literal[
            "PROFILE_SCOPE",
            "WRITER_SCOPE",
            "NO_MUTATION_TOOL",
            "PROFILE_TOOLS",
            "WRITER_PATHS",
            "UNTRACKED_TARGET",
            "INEXACT_PATH",
        ]
        | None
    ) = None
    plan_error_fields: list[str] | None = None
    planned_nodes: int | None = Field(None, ge=0)
    plan_edges: int | None = Field(None, ge=0)
    plan_waves: int | None = Field(None, ge=0)
    sealed_changes: int | None = Field(None, ge=0)
    staged_outputs: list[str] | None = None


DeliveryCode = Literal[
    "CONTEXT_OUTPUT_TRUNCATED",
    "CONTEXT_OUTPUT_FILTERED",
    "CONTEXT_UNFINISHED_TOOL_TURN",
    "CONTEXT_UNKNOWN_STOP",
    "CONTEXT_TERMINAL_OUTPUT_MISMATCH",
    "CONTEXT_INVALID_TEXT",
    "CONTEXT_INVALID_JSON",
    "CONTEXT_INVALID_ENVELOPE",
    "CONTEXT_INVALID_PORT_TYPE",
    "CONTEXT_MAX_BYTES_EXCEEDED",
    "CONTEXT_EXPECTED_OBJECT",
    "CONTEXT_MISSING_FIELD",
    "CONTEXT_MISSING_OUTPUT",
    "CONTEXT_MISSING_PORT",
]


TokenCount = Annotated[int, Field(ge=0, strict=True)]


class AdmissionRejection(Record):
    used_tokens: TokenCount
    reserved_tokens: TokenCount
    written_off_tokens: TokenCount
    remaining_tokens: TokenCount
    raw_prompt_estimate: TokenCount
    scaled_prompt_estimate: TokenCount
    completion_reserve: TokenCount
    estimated_tokens: TokenCount


class WorkerExecution(Record):
    max_turns: int = Field(ge=1, le=20, strict=True)
    turns_used: int = Field(ge=0, le=20, strict=True)
    request_attempts: int = Field(ge=0, strict=True)
    stop_reason: (
        Literal[
            "success",
            "max_turns",
            "budget_exceeded",
            "context_pressure",
            "tool_error",
            "verification_failed",
            "blocked_dependency",
            "user_cancelled",
            "doom_loop",
            "provider_unavailable",
            "side_effect_unknown",
            "unknown",
        ]
        | None
    ) = None
    provider_stop: (
        Literal["end_turn", "tool_use", "max_tokens", "content_filter", "unknown"] | None
    ) = None
    closeout_enabled: bool = Field(strict=True)
    phase: Literal["normal", "remind", "finish_tools", "text_only"]
    closeout_issue: Literal["work_pending", "tool_blocked", "incomplete"] | None = None
    admission_rejection: AdmissionRejection | None = None
    # Only reported requests are included. Rejections have their own record.
    completion_reserves: list[TokenCount] | None = None
    reader_brief: bool | None = Field(default=None, strict=True)
    reader_preferred_tokens: TokenCount | None = None
    reader_headroom: TokenCount | None = None


class Span(Record):
    kind: Literal["model", "tool", "worker", "write", "context", "budget", "agent", "verifier"]
    name: str = Field(max_length=140)
    span_id: str = ""
    parent: str | None = None
    source: str = "adapter"
    node_index: int | None = Field(None, ge=1)
    worker_execution: WorkerExecution | None = None
    step_index: int | None = Field(None, ge=1)
    diagnostic_code: (
        Literal[
            "OK",
            "UNKNOWN",
            "INVALID_ARGUMENT",
            "GRAPH_SCOPE_DENIED",
            "GRAPH_TOOL_NOT_GRANTED",
            "POLICY_DENIED",
            "READ_OFFSET_RANGE",
            "READ_BACKEND",
            "WRITE_BACKEND",
            "EDIT_NO_MATCH",
            "EDIT_AMBIGUOUS",
            "INTERRUPTED",
            "TOOL_ERROR",
            "EFFECT_UNCERTAIN",
            "MISSING_REQUIRED_CONTEXT",
            "CONTEXT_DENIED",
            "CONTEXT_SCOPE_MISMATCH",
            "CONTEXT_INVALID",
            "CONTEXT_CORRUPT",
            "BLOCKED_DEPENDENCY",
            "GRAPH_TOOL_FAILED",
            "GRAPH_WORKER_TIMEOUT",
            "GRAPH_WRITE_MISSING",
            "BUDGET_EXHAUSTED",
            "PROVIDER_FAILURE",
            "PROVIDER_USAGE_UNKNOWN",
            "TASK_EXECUTION_FAILED",
        ]
        | DeliveryCode
        | None
    ) = None
    recovered: bool | None = None
    fault_effect: FaultEffect | None = None
    fault_at: int | None = Field(None, ge=1)
    time_ms: int | None = Field(None, ge=0)
    duration_ms: int | None = Field(None, ge=0)
    status: Literal["ok", "error", "denied", "invalid", "unknown", "fault", "retry"] = "unknown"
    signature: str | None = None
    evidence: list[str] = Field(default_factory=list)
    sent: int | None = Field(None, ge=0)
    received: int | None = Field(None, ge=0)
    cached: int | None = Field(None, ge=0)
    estimated_input: int | None = Field(None, ge=0)
    effective_max_tokens: int | None = Field(None, ge=1, strict=True)
    remaining_tokens: int | None = Field(None, ge=0)
    reasoning_tokens: int | None = Field(None, ge=0)
    reasoning_observed: bool | None = None
    history_restored: int | None = Field(None, ge=0)
    http_status: int | None = None


class Receipt(Record):
    slot: Slot
    execution: Execution
    note: str = ""
    duration_ms: int = Field(ge=0)
    telemetry: Telemetry = Telemetry()
    input_digest: str
    files: dict[str, str] | None = None
    trace: list[Span] = Field(default_factory=list)
    service: dict[str, JsonValue] = Field(default_factory=dict)


class Grade(Record):
    receipt: Receipt
    verdict: Verdict
    functional: Verdict
    checks: dict[str, bool] = Field(default_factory=dict)
    changed: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    reason: str = ""
    checker_digest: str
