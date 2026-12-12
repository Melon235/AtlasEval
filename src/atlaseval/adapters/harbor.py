"""One Harbor trial per AtlasEval slot. Harbor owns only execution and artifacts."""

import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from ..domain import Execution, Telemetry
from ..ports import InfrastructureError, Request, Response
from ..storage import fingerprint, read_json, snapshot
from .process import invoke

AGENTS = {"qwen": "qwen-coder", "kimi": "kimi-code", "harbor-nop": "nop"}


def build_task(req: Request) -> Path:
    task = req.scratch / "atlas-task"
    env = task / "environment"
    env.mkdir(parents=True)
    shutil.copytree(req.workspace, env / "seed")
    seed_digest = fingerprint(snapshot(req.workspace))
    (env / "Dockerfile").write_text(
        f"FROM python:3.12-slim\n# seed={seed_digest}\nWORKDIR /app\nCOPY seed/ /app/\n"
    )
    (task / "instruction.md").write_text(req.prompt)
    (task / "task.toml").write_text(f"""schema_version = "1.4"
artifacts = ["/app"]
[task]
name = "atlaseval/atlas-task"
[agent]
timeout_sec = {req.timeout}.0
[environment]
cpus = 1
memory_mb = 2048
""")
    return task


def project(result: dict, trace: Path) -> Telemetry:
    usage = result.get("agent_result") or {}
    agent = result.get("agent_info") or {}
    inputs, outputs = usage.get("n_input_tokens"), usage.get("n_output_tokens")
    tokens = inputs + outputs if inputs is not None and outputs is not None else None
    tools = None
    if trace.is_file() and not trace.is_symlink():
        try:
            steps = read_json(trace)["steps"]
            tools = [
                call["function_name"] for step in steps for call in step.get("tool_calls") or []
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            tools = None
    return Telemetry(
        tokens=tokens,
        cost_usd=usage.get("cost_usd"),
        model=(agent.get("model_info") or {}).get("name"),
        version=agent.get("version"),
        tool_scope="atif-root",
        tools=tools,
        tool_calls=len(tools) if tools is not None else None,
    )


def run(req: Request, *, dry_run: bool = False) -> Response:
    task = build_task(req)
    agent = AGENTS[req.agent.kind]
    jobs = req.scratch / "jobs"
    args = [
        os.environ.get("HARBOR_BIN", "harbor"),
        "run",
        "--path",
        str(task),
        "--agent",
        agent,
        "--jobs-dir",
        str(jobs),
        "--job-name",
        "trial",
        "--env",
        "docker",
        "--n-concurrent",
        "1",
        "--max-retries",
        "0",
        "--disable-verification",
        "--quiet",
    ]
    env = {**os.environ, "HARBOR_DISABLE_TELEMETRY": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "True"}
    if dry_run:
        args.append("--dry-run")
        env["DEEPSEEK_API_KEY"] = "placeholder"
    if req.agent.live:
        key = env["DEEPSEEK_API_KEY"]
        url = env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        prefix = "OPENAI" if agent == "qwen-coder" else "KIMI_MODEL"
        env[prefix + "_API_KEY"] = key
        env[prefix + "_BASE_URL"] = url
        endpoint = urlsplit(url)
        if (
            not endpoint.hostname
            or endpoint.username
            or endpoint.password
            or endpoint.query
            or endpoint.fragment
        ):
            raise InfrastructureError(
                "use a provider base URL without credentials or query parameters"
            )
        args.extend(["--model", f"deepseek/{req.model}", "--base-url", url])
        if req.agent.version:
            args.extend(["--agent-kwarg", "version=" + req.agent.version])
    # Harbor enforces the agent limit; its container setup has a separate watchdog.
    try:
        code, _ = invoke(args, req.scratch, req.timeout + 600, env)
    except subprocess.TimeoutExpired as exc:
        raise InfrastructureError("Harbor job watchdog expired") from exc
    if dry_run:
        if code:
            raise InfrastructureError(f"Harbor dry run failed (exit {code})")
        return Response(None, note="dry-run")
    results = list((jobs / "trial").glob("*/result.json"))
    if len(results) != 1:
        raise InfrastructureError(f"Harbor: expected one trial receipt (exit {code})")
    trial = results[0].parent
    data = read_json(results[0])
    info = project(data, trial / "agent" / "trajectory.json")
    error = (data.get("exception_info") or {}).get("exception_type")
    if error == "AgentTimeoutError":
        return Response(None, Execution.TIMEOUT, info, "Harbor agent timeout")
    if error or code:
        return Response(
            None, Execution.INFRA, info, "Harbor execution error: " + str(error or code)
        )
    if data["agent_info"]["name"] != agent:
        raise InfrastructureError("unexpected Harbor agent")
    if req.agent.live and info.model not in (req.model, f"deepseek/{req.model}"):
        raise InfrastructureError("unexpected Harbor model")
    output = trial / "artifacts" / "app"
    if not output.is_dir():
        raise InfrastructureError("Harbor did not collect /app")
    return Response(output, telemetry=info)
