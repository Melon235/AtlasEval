"""τ²-Bench text runs. The user scenario is private to the simulator."""

import re
from pathlib import Path

from ..storage import fingerprint, sha
from .protocol import (
    Case,
    Dataset,
    Observation,
    Options,
    Run,
    Scope,
    directory,
    document,
    regular,
    required,
    reward,
    select,
    unique,
)

TERMINATIONS = {
    "user_stop",
    "agent_stop",
    "max_steps",
    "timeout",
    "too_many_errors",
    "agent_error",
    "user_error",
    "infrastructure_error",
    "context_window_exceeded",
    "unexpected_error",
}


def _task_id(value: str) -> str:
    # Telecom IDs encode private scenarios, often with [tags] and '|'. They
    # are data, never path components, agent-facing prompts or shell source.
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9\[][A-Za-z0-9_\[\]|:.-]{0,511}", value
    ):
        raise ValueError("invalid τ² task id")
    return value


def _task_digest(row: dict) -> str:
    # Upstream serializes optional fields and fills defaults when dumping Results.
    # Normalize those fields, preserving tool arguments (including explicit nulls).
    criteria = row["evaluation_criteria"]
    if not isinstance(criteria, dict) or not criteria or not row["user_scenario"]["instructions"]:
        raise ValueError("expected a user scenario and evaluation criteria")
    basis = criteria.get("reward_basis", ["DB", "COMMUNICATE"])
    if not isinstance(basis, list) or not basis or not all(isinstance(x, str) and x for x in basis):
        raise ValueError("invalid reward_basis")
    actions = criteria.get("actions")
    if actions is not None:
        if not isinstance(actions, list):
            raise ValueError("invalid action list")
        actions = [
            {"requestor": "assistant", "compare_args": None, "info": None, **a} for a in actions
        ]
    instructions = row["user_scenario"]["instructions"]
    if isinstance(instructions, dict):
        instructions = {"known_info": None, "unknown_info": None, **instructions}
    assertions = criteria.get("env_assertions")
    if assertions is not None:
        assertions = [{"message": None, "assert_value": True, **item} for item in assertions]
    normalized = {
        "actions": actions,
        "reward_basis": basis,
        "env_assertions": assertions,
        **{k: criteria.get(k) for k in ("communicate_info", "nl_assertions")},
    }
    return fingerprint(
        {
            "id": row["id"],
            "evaluation_criteria": normalized,
            "instructions": instructions,
            "initial_state": row.get("initial_state"),
            "persona": row["user_scenario"].get("persona"),
        }
    )


class TauBench:
    name = "tau2-bench"
    default_split = "test"
    runner = "tau2"
    metric = "avg_reward"
    binding = "domain+task_ids+scenario+initial_state+criteria"

    def load(self, source: Path, scope: Scope, ids: list[str]) -> Dataset:
        directory(source)
        if not scope.domain or source.name != scope.domain:
            raise ValueError("pass --domain matching the τ² domain directory")
        rows, digest = document(source / "tasks.json")
        splits, split_digest = document(source / "split_tasks.json")
        available = unique([r["id"] for r in rows], _task_id)
        split = unique(splits[scope.split], _task_id)
        if not split <= available:
            raise ValueError("split contains unknown tasks")
        tasks = {r["id"]: r for r in rows}
        cases = {
            key: Case(
                key, _task_digest(tasks[key]), {"domain": scope.domain}, {"handle": f"case-{i:05d}"}
            )
            for i, key in enumerate(select(split, ids, _task_id), 1)
        }
        resources = {
            p.name: sha(regular(p))
            for p in (source / "policy.md", source / "db.json")
            if p.exists() or p.is_symlink()
        }
        return Dataset(scope, fingerprint([digest, split_digest, resources]), cases, resources)

    def command(self, data: Dataset, source: Path, opt: Options) -> list[str]:
        if not opt.model or not opt.user_model or opt.predictions:
            raise ValueError("tau2-bench requires --model and --user-model and no predictions")
        domain = source.resolve()
        if domain.parent.name != "domains" or domain.parent.parent.name != "tau2":
            raise ValueError(
                "τ² planning requires the upstream DATA_DIR/tau2/domains/<domain> layout"
            )
        return [
            "env",
            f"TAU2_DATA_DIR={domain.parents[2]}",
            "tau2",
            "run",
            "--domain",
            data.scope.domain,
            "--agent",
            opt.agent,
            "--agent-llm",
            opt.model,
            "--user-llm",
            opt.user_model,
            "--task-split-name",
            data.scope.split,
            "--task-ids",
            *data.cases,
            "--num-trials",
            str(data.scope.samples),
            "--max-concurrency",
            "1",
            "--save-to",
            opt.run_id,
        ]

    def results(self, data: Dataset, path: Path) -> Run:
        report, digest = document(path)
        info = report["info"]
        if report.get("simulation_index") or report.get("storage_format", "json") != "json":
            raise ValueError("expected a monolithic text results.json")
        if (
            info["environment_info"]["domain_name"] != data.scope.domain
            or type(info["num_trials"]) is not int
            or info["num_trials"] != data.scope.samples
        ):
            raise ValueError("τ² domain or trial count mismatch")
        policy = data.resources.get("policy.md")
        if policy and sha(required(info["environment_info"]["policy"]).encode()) != policy:
            raise ValueError("τ² environment policy changed")
        if unique([r["id"] for r in report["tasks"]], _task_id) != set(data.cases):
            raise ValueError("τ² task selection mismatch")
        for task in report["tasks"]:
            if _task_digest(task) != data.cases[task["id"]].digest:
                raise ValueError("τ² task scenario or evaluation criteria changed")
        agent, user = info["agent_info"], info["user_info"]
        required(agent["implementation"])
        required(user["implementation"])
        conditions = fingerprint(
            {
                key: info.get(key)
                for key in (
                    "environment_info",
                    "user_info",
                    "max_steps",
                    "max_errors",
                    "language",
                    "git_commit",
                    "domain_tools_version",
                    "communicate_scoring",
                    "semantic_communicate",
                    "benchmark",
                )
            }
        )
        simulations = report["simulations"]
        if not isinstance(simulations, list):
            raise ValueError("expected simulations array")
        seen = set()
        observations = []
        for sim in simulations:
            sid = required(sim["id"])
            if sid in seen:
                raise ValueError("duplicate simulation id")
            seen.add(sid)
            reason = sim["termination_reason"]
            if reason not in TERMINATIONS:
                raise ValueError("unknown termination reason")
            score = None
            if reason != "infrastructure_error" and sim.get("reward_info") is not None:
                score = reward(sim["reward_info"]["reward"])
            observations.append(Observation(sim["task_id"], sim["trial"], score, reason, digest))
        return Run(observations, digest, fingerprint(agent), conditions)
