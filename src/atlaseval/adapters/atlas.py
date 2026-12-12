"""Use AtlasRuntime's own Host. Never infer delivery from a tool proposal."""

import json
import os
from pathlib import Path

from ..domain import Execution, Telemetry
from ..ports import InfrastructureError, Request, Response
from ..storage import read_json
from .process import invoke


def project(session: dict) -> Telemetry:
    metrics = session.get("metrics") or {}
    main = session.get("main") or {}
    calls = main.get("tool_calls")
    requests = session.get("model_requests") or {}
    totals = (session.get("delegation") or {}).get("totals") or {}
    returned = sorted(
        {r["returned_model"] for r in requests.get("records", []) if r.get("returned_model")}
    )
    return Telemetry(
        workers_started=totals.get("children_started"),
        workers_completed=totals.get("children_completed"),
        returned_models=returned or None,
        model=session.get("model"),
        tokens=metrics.get("system_total_tokens"),
        requests=requests.get("requests_total"),
        main_peak_tokens=metrics.get("main_peak_context_tokens"),
        child_input_tokens=metrics.get("child_total_prompt_tokens"),
        tool_calls=len(calls) if calls is not None else None,
        tools=calls,
        tool_scope="main",
        rounds=metrics.get("delegation_rounds"),
        peak_workers=metrics.get("max_observed_child_concurrency"),
        handoff_reads=(session.get("handoff_reads") or {}).get("read_calls"),
    )


def run(req: Request) -> Response:
    scripted = req.agent.kind == "atlas-offline"
    root = req.scratch / "atlas-runs"
    provider = "deterministic" if scripted else "deepseek"
    argv = [
        os.environ.get("ATLAS_BIN", "atlas"),
        "run",
        req.prompt,
        "--provider",
        provider,
        "--mode",
        req.agent.mode,
        "--workspace",
        req.workspace.name,
        "--runs-root",
        str(root),
        "--json",
    ]
    if scripted:
        argv.append("--no-sandbox")
    env = {**os.environ, "ATLASOS_WORKSPACE_ROOTS": str(req.workspace.parent)}
    if scripted:
        env.pop("DEEPSEEK_API_KEY", None)
    code, raw = invoke(argv, req.scratch, req.timeout, env)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise InfrastructureError(f"Atlas CLI: no valid receipt (exit {code})") from exc
    paths = list(root.glob("app-*/goal-app-*/session.json"))
    if len(paths) != 1 or not isinstance(data, dict):
        raise InfrastructureError("Atlas CLI: missing or ambiguous run")
    session_path = paths[0]
    session = read_json(session_path)
    run = session_path.parent.parent
    if (
        data.get("run_id") != run.name
        or session.get("provider") != provider
        or session.get("delegation_enabled") != (req.agent.mode == "main_dynamic")
    ):
        raise InfrastructureError("Atlas run identity mismatch")
    info = project(session)
    if not scripted and (session.get("isolation") != "sandbox" or info.model != req.model):
        raise InfrastructureError("Atlas model or isolation mismatch")
    if code != 0 or data.get("status") != "COMPLETED" or session.get("status") != "succeeded":
        failure = str(data.get("failure_class") or "unknown").lower()
        if "budget" in failure:
            return Response(None, Execution.BUDGET, info, "atlas budget")
        if any(k in failure for k in ("sandbox", "preflight", "provider", "transport")):
            return Response(None, Execution.INFRA, info, "atlas provider or sandbox failure")
        return Response(None, Execution.ERROR, info, "atlas execution failed")
    # For live runs the Host seed is unchanged. Score the exported tree, never the seed.
    output: Path = run / "workspace" if scripted else session_path.parent / "workspace"
    if not output.is_dir():
        raise InfrastructureError("Atlas did not export the workspace")
    return Response(output, telemetry=info)
