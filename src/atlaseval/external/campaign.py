"""A locked, deterministic task × sample × agent schedule. No subprocesses here."""

from pathlib import Path

import yaml
from pydantic import Field, model_validator

from ..domain import Agent, GatewayConfig, Name, Record, relative
from ..storage import fingerprint
from .core import pack_id
from .protocol import Dataset, regular
from .swe import SWEBench
from .tau import TauBench
from .terminal import TerminalBench

CONTROLS = {"harbor-nop", "harbor-oracle"}
WORKSPACE = {"atlas", "qwen", "kimi", "command"}


class Campaign(Record):
    name: Name
    agents: list[Agent] = Field(min_length=1, max_length=24)
    model: str | None = Field(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,150}$")
    gateway: GatewayConfig | None = None
    jobs: int = Field(1, ge=1, le=8)
    timeout_seconds: int = Field(300, ge=1, le=3600)
    verifier_timeout_seconds: int = Field(600, ge=1, le=7200)
    grade_swe: bool = False
    terminal_preinstalled: bool = False
    terminal_mode: str = Field("native", pattern="^(native|workspace)$")
    new_files: dict[str, list[str]] = Field(default_factory=dict)
    tau_max_steps: int = Field(20, ge=1, le=200)

    @model_validator(mode="after")
    def contract(self):
        if len({a.name.casefold() for a in self.agents}) != len(self.agents):
            raise ValueError("duplicate agent name")
        for a in self.agents:
            if a.kind not in WORKSPACE | CONTROLS or a.source or a.faults:
                raise ValueError("unsupported external agent, source override or fault schedule")
            if (a.kind != "atlas" and a.mode != "main_direct") or (
                a.version and a.kind not in {"kimi", "qwen"}
            ):
                raise ValueError("invalid mode or CLI version override")
            if a.kind in CONTROLS and (self.gateway or a.options):
                raise ValueError("run unmetered Harbor controls separately")
            if (a.live or a.limits.model_dump(exclude_none=True)) and not self.gateway:
                raise ValueError("model-backed agents and limits require a gateway")
        if bool(self.model) != bool(self.gateway):
            raise ValueError("configure model and gateway together")
        if self.paid:
            g = self.gateway
            if not (
                g.input_per_million and g.output_per_million and g.run_cost and g.budget_account
            ):
                raise ValueError(
                    "paid campaigns require prices, run_cost and a shared budget account"
                )
            if any(a.kind == "command" for a in self.agents):
                raise ValueError("custom commands are supported only for offline calibration")
        if self.gateway and any(a.kind in {"kimi", "qwen"} for a in self.agents):
            if self.gateway.bind == "127.0.0.1":
                raise ValueError("configure a Docker-reachable gateway bind and docker_host")
        for paths in self.new_files.values():
            if len({relative(p) for p in paths}) != len(paths):
                raise ValueError("duplicate new file grant")
        return self

    @property
    def paid(self):
        return self.gateway is not None and self.gateway.provider == "openai"

    def lane(self, data: Dataset):
        suite = data.scope.suite
        if suite != SWEBench.name and self.grade_swe:
            raise ValueError("grade_swe requires swe-bench")
        if suite != TerminalBench.name and self.terminal_mode != "native":
            raise ValueError("terminal_mode only applies to terminal-bench")
        if self.terminal_preinstalled and (
            suite != TerminalBench.name
            or self.terminal_mode != "native"
            or any(a.kind not in {"qwen", "kimi"} for a in self.agents)
        ):
            raise ValueError(
                "terminal_preinstalled requires native Terminal-Bench Qwen/Kimi agents"
            )
        if not set(self.new_files) <= set(data.cases):
            raise ValueError("new_files refers to an unselected task")
        allowed = WORKSPACE
        if suite == TerminalBench.name and self.terminal_mode == "native":
            allowed = {"kimi", "qwen"} | CONTROLS
            if self.new_files:
                raise ValueError("native terminal tasks control their own write scope")
        if allowed == WORKSPACE and any(a.kind in CONTROLS for a in self.agents):
            raise ValueError("Harbor controls require native Terminal-Bench")
        if any(a.kind not in allowed for a in self.agents):
            raise ValueError(
                "native Terminal-Bench supports Qwen/Kimi or controls; explicitly select terminal_mode: workspace for Atlas"
            )
        if suite == TauBench.name and (not self.gateway or self.new_files):
            raise ValueError("τ² needs a metered simulator and manages its own action file")
        return {
            SWEBench.name: "git-patch",
            TerminalBench.name: "terminal-" + self.terminal_mode,
            TauBench.name: "dialogue",
        }[suite]


def load_campaign(path: Path) -> Campaign:
    return Campaign.model_validate(yaml.safe_load(regular(path, 1024**2)))


def schedule(data: Dataset, config: Campaign):
    lane = config.lane(data)
    slots = []
    for sample in range(data.scope.samples):
        # Rotate only new repeated SWE campaigns. Existing sealed schedules stay identical.
        agents = config.agents
        if data.scope.suite == SWEBench.name:
            offset = sample % len(agents)
            agents = agents[offset:] + agents[:offset]
        for case in data.cases.values():
            for agent in agents:
                slots.append(
                    dict(
                        id=f"X-{len(slots) + 1:06d}",
                        agent=agent.name,
                        task=case.handle,
                        index=sample,
                    )
                )
    return {
        "schema": "atlaseval.campaign/1",
        "name": config.name,
        "scope": data.scope.model_dump(),
        "manifest_sha256": pack_id(data),
        "config_sha256": fingerprint(config.model_dump()),
        "lane": lane,
        "model": config.model,
        "jobs": config.jobs,
        "timeout_seconds": config.timeout_seconds,
        "grade_swe": config.grade_swe,
        "terminal_preinstalled": config.terminal_preinstalled,
        "tau_max_steps": config.tau_max_steps,
        "verifier_timeout_seconds": config.verifier_timeout_seconds,
        "gateway": config.gateway.model_dump(exclude={"key_env", "url_env"})
        if config.gateway
        else None,
        "agents": [
            a.model_dump(include={"name", "kind", "mode", "version", "limits"})
            for a in config.agents
        ],
        "slots": slots,
    }
