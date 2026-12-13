"""One Harbor trial per AtlasEval slot. Harbor owns only execution and artifacts."""

import os
import re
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
    base = (
        os.environ.get("ATLAS_EVAL_CLIENT_IMAGE", "python:3.12-slim")
        if req.agent.live
        else "python:3.12-slim"
    )
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:@_-]*", base):
        raise InfrastructureError("invalid client image")
    (env / "Dockerfile").write_text(
        f"FROM {base}\n# seed={seed_digest}\nWORKDIR /app\nCOPY seed/ /app/\n"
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


def configure_client(req: Request, args: list[str], *, dry_run=False, custom_image=False):
    agent = AGENTS.get(req.agent.kind)
    env = {
        **(os.environ if req.client_env is None else req.client_env),
        "HARBOR_DISABLE_TELEMETRY": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }
    if req.base_url or not req.agent.live:
        env.pop(req.key_env, None)
    env.pop("OPEN_SANDBOX_API_KEY", None)
    if req.base_url:
        env.update(DEEPSEEK_BASE_URL=req.base_url, DEEPSEEK_API_KEY=req.token)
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
        if req.base_url:
            for name in ("NO_PROXY", "no_proxy"):
                args.extend(["--agent-env", f"{name}={endpoint.hostname},localhost,127.0.0.1"])
        if custom_image and os.environ.get("ATLAS_EVAL_CLIENT_IMAGE"):
            args.extend(["--agent-kwarg", "skip_install=true"])
        if req.agent.version:
            args.extend(["--agent-kwarg", "version=" + req.agent.version])
    return env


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
    env = configure_client(req, args, dry_run=dry_run, custom_image=True)
    # Harbor enforces the agent limit; its container setup has a separate watchdog.
    try:
        # Harbor handles SIGTERM by cancelling its trial and removing the Compose project.
        # The metered gateway stops admitting requests at the original deadline.
        code, _ = invoke(
            args,
            req.scratch,
            req.timeout if req.base_url else req.timeout + 600,
            env,
            terminate_grace=30,
        )
    except subprocess.TimeoutExpired as exc:
        if req.base_url:
            raise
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
    from ..trace import atif_spans

    req.spans.extend(atif_spans(trial / "agent" / "trajectory.json"))
    error = (data.get("exception_info") or {}).get("exception_type")
    if error == "AgentTimeoutError":
        return Response(None, Execution.TIMEOUT, info, "Harbor agent timeout")
    if error or code:
        return Response(
            None, Execution.INFRA, info, "Harbor execution error: " + str(error or code)
        )
    if data["agent_info"]["name"] != agent:
        raise InfrastructureError("unexpected Harbor agent")
    if req.agent.version and info.version != req.agent.version:
        raise InfrastructureError("Harbor CLI version mismatch")
    if req.agent.live and info.model not in (req.model, f"deepseek/{req.model}"):
        raise InfrastructureError("unexpected Harbor model")
    output = trial / "artifacts" / "app"
    if not output.is_dir():
        raise InfrastructureError("Harbor did not collect /app")
    return Response(output, telemetry=info)


def inspect_trials(source: Path):
    """Project official verifier rewards separately from AtlasEval's grades."""
    from math import isfinite

    from ..trace import atif_spans

    items = []
    if source.is_file():
        files = [source]
    elif (source / "agent").is_dir():
        files = [source / "result.json"]
    else:
        files = sorted(source.glob("*/result.json"))
    for path in files:
        if not path.is_file() or path.is_symlink():
            continue
        result = read_json(path)
        if "agent_info" not in result or "task_name" not in result:
            continue
        trace = path.parent / "agent" / "trajectory.json"
        rewards = (result.get("verifier_result") or {}).get("rewards") or {}
        error = (result.get("exception_info") or {}).get("exception_type")
        if not isinstance(rewards, dict) or not all(
            type(v) in (float, int) and isfinite(v) for v in rewards.values()
        ):
            raise ValueError("expected finite numeric Harbor rewards")
        spans = list(atif_spans(trace))
        items.append(
            {
                "task": result["task_name"],
                "task_checksum": result.get("task_checksum"),
                "source": result.get("source"),
                "agent": result["agent_info"].get("name"),
                "telemetry": project(result, trace).model_dump(exclude_none=True),
                "error": error,
                "upstream_rewards": rewards if rewards and not error else None,
                "trace": [s.model_dump(exclude_none=True) for s in spans],
            }
        )
    if not items:
        raise ValueError("no Harbor trials found")
    return {"origin": "harbor", "independent_grading": False, "trials": items}
