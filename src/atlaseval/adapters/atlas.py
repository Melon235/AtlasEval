"""Use AtlasRuntime's own Host. Never infer delivery from a tool proposal."""

import json
import os
import re
import shutil
from pathlib import Path

from ..domain import Execution, Span, Telemetry
from ..ports import InfrastructureError, Request, Response
from ..storage import read_json
from .process import invoke


def project(session: dict) -> Telemetry:
    metrics = session.get("metrics") or {}
    main = session.get("main") or {}
    calls = main.get("tool_calls")
    requests = session.get("model_requests") or {}
    totals = (session.get("delegation") or {}).get("totals") or {}
    sandbox = session.get("sandbox") or {}
    probes = sandbox.get("host_separation") or {}
    expected = {
        "host_only_visible": False,
        "sandbox_only_visible_on_host": False,
        "sandbox_only_read_back": True,
    }
    separated = None
    if all(isinstance(probes.get(k), bool) for k in expected):
        separated = all(probes[k] == v for k, v in expected.items())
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
        sandbox_provider=sandbox.get("provider"),
        sandbox_network_probe=sandbox.get("network_probe"),
        sandbox_host_separation=separated,
        sandbox_destroyed=sandbox.get("destroyed"),
    )


def host_python():
    exe = shutil.which(os.environ.get("ATLAS_BIN", "atlas")) or "atlas"
    return os.environ.get("ATLAS_PYTHON", str(Path(exe).with_name("python")))


def probe_exports(exp):
    """Exercise the exact seed/export helpers of the selected Atlas installation."""
    import subprocess
    import tempfile

    from ..storage import snapshot
    from ..tasks import prepare

    if not any(a.kind == "atlas" and a.mode in {"main_direct", "main_dynamic"} for a in exp.agents):
        raise ValueError("the export probe requires an Atlas main_direct or main_dynamic agent")
    with tempfile.TemporaryDirectory() as tmp:
        payload = {}
        for name in exp.tasks:
            work = Path(tmp) / name
            task = prepare(name, work, exp.cases)
            payload[name] = [sorted(snapshot(work)), task.allowed]
        try:
            code, raw = invoke(
                [host_python(), "-I", str(Path(__file__).with_name("atlas_exports.py"))],
                Path(tmp),
                max(30, 25 * len(payload)),
                {"PATH": os.environ["PATH"]},
                json.dumps(payload).encode(),
            )
        except subprocess.TimeoutExpired as error:
            raise ValueError("Atlas export probe timed out") from error
    if code:
        raise ValueError("Atlas export probe failed, check ATLAS_PYTHON and task paths")
    result = json.loads(raw)
    if (
        not isinstance(result, dict)
        or result.keys() != payload.keys()
        or any(
            not isinstance(counts, dict)
            or set(counts) != {"seed_loss", "export_loss", "missing_targets"}
            or any(type(n) is not int or n < 0 for n in counts.values())
            for counts in result.values()
        )
    ):
        raise ValueError("incomplete Atlas export probe")
    return {key: counts for key, counts in result.items() if any(counts.values())}


_PINNED_ATLAS = """
import pathlib, runpy, sys
src = pathlib.Path(sys.argv.pop(1))
host = sys.argv.pop(1)
sys.path.insert(0, str(src))
import atlasos
if pathlib.Path(atlasos.__file__).resolve() != src / "atlasos" / "__init__.py":
    raise ImportError("Atlas import did not resolve to selected snapshot")
if host:
    sys.path.insert(0, str(pathlib.Path(host).parent))
    runpy.run_path(host, run_name="__main__")
else:
    runpy.run_module("atlasos.app.cli", run_name="__main__", alter_sys=True)
"""


def _pinned_env(env):
    # Pinned hosts get a temporary gateway credential, never unrelated host secrets.
    allowed = {
        "PATH",
        "HOME",
        "SYSTEMROOT",
        "LANG",
        "LC_ALL",
        "NO_PROXY",
        "no_proxy",
        "OPEN_SANDBOX_ENDPOINT",
        "OPEN_SANDBOX_API_KEY",
        "ATLASOS_SANDBOX_IMAGE",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "ATLASOS_WORKSPACE_ROOTS",
    }
    return {k: v for k, v in env.items() if k in allowed}


def pinned_python(req, host=""):
    return [host_python(), "-I", "-B", "-c", _PINNED_ATLAS, str(req.source_root / "src"), host]


def host_call(req: Request, root: Path, env: dict, *, check=False):
    args = [host_python(), str(Path(__file__).with_name("atlas_host.py"))]
    if req.source_root:
        args = pinned_python(req, args[1])
    if check:
        args.append("--check")
        env.update(
            DEEPSEEK_API_KEY="preflight-only",
            OPEN_SANDBOX_ENDPOINT=env.get("OPEN_SANDBOX_ENDPOINT") or "127.0.0.1:1",
        )
    payload = {
        "workspace": str(req.workspace),
        "root": str(root),
        "mode": req.agent.mode,
        "prompt": req.prompt,
        "model": req.model,
        "tokens": req.agent.limits.tokens,
        "new_paths": list(req.new_paths),
        "write_paths": list(req.write_paths),
        "timeout": req.timeout,
        **req.agent.options,
        "context_faults": [rule.at for rule in req.agent.faults if rule.target == "context"],
    }
    if req.source_root:
        env = _pinned_env(env)
    return invoke(args, req.scratch, req.timeout, env, json.dumps(payload).encode())


def graph_spans(events):
    """Build a worker tree, preserving Host action order within the run."""
    for idx, item in enumerate(events, 1):
        node = item["node"]
        worker = item["kind"] == "worker"
        known = {
            "worker": {"reader", "writer", "final"},
            "tool": {"file_read", "file_write", "file_edit"},
            "context": {"json_handoff", "context_delivery"},
        }[item["kind"]]
        yield Span(
            kind=item["kind"],
            source="atlas-dag",
            span_id=f"n{node}" if worker else f"a{idx}",
            parent=None if worker else f"n{node}",
            name=item["name"] if item["name"] in known else "other",
            status=item["status"],
            node_index=node,
            diagnostic_code=item["code"],
            worker_execution=item.get("worker_execution") if worker else None,
            recovered=item.get("recovered"),
            fault_effect=item.get("fault_effect"),
            fault_at=item.get("fault_at"),
        )


def graph_response(req: Request, root: Path, data: dict) -> Response:
    if data.get("mode") != "planned_dag" or data.get("model") != req.model:
        raise InfrastructureError("Atlas graph identity mismatch")
    meta = data["graph"]
    agent = getattr(req, "agent", None)
    fixed = agent.options.get("fixed_graph") if agent is not None else None
    if meta.get("fixed_graph") != fixed or (
        fixed and (not meta.get("fixed_graph_sha256") or meta.get("planner_attempts") != 0)
    ):
        raise InfrastructureError("Atlas fixed graph identity mismatch")
    info = project({"model": req.model, "sandbox": data.get("sandbox")})
    tools = data.get("tools")
    info = Telemetry.model_validate(
        {
            **info.model_dump(),
            **meta,
            "tool_scope": "planned_dag",
            "tools": tools,
            "tool_calls": len(tools) if tools is not None else None,
        }
    )
    if data.get("observations"):
        req.spans.extend(graph_spans(data["observations"]))
    if data.get("status") != "COMPLETED":
        reason = str(data.get("failure", ""))
        if not re.fullmatch("[A-Z0-9_]{1,80}", reason):
            raise InfrastructureError("invalid Atlas graph failure code")
        if "BUDGET" in reason:
            status = Execution.BUDGET
        elif reason == "DEADLINE":
            status = Execution.TIMEOUT
        elif any(
            k in reason for k in ("SANDBOX", "PROVIDER", "SNAPSHOT", "TRANSPORT", "INTEGRITY")
        ):
            status = Execution.INFRA
        else:
            status = Execution.ERROR
        return Response(None, status, info, "atlas graph: " + reason)
    if not (
        info.plan_digest
        and info.planned_nodes
        and info.sandbox_provider == "opensandbox"
        and info.sandbox_network_probe == "PASS"
        and info.sandbox_host_separation
        and info.sandbox_destroyed
        and (root / "export").is_dir()
    ):
        raise InfrastructureError("incomplete Atlas graph isolation or export evidence")
    return Response(root / "export", telemetry=info)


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
        if req.source_root:
            argv = [*pinned_python(req), *argv[1:]]
    env = dict(os.environ if req.client_env is None else req.client_env)
    env["ATLASOS_WORKSPACE_ROOTS"] = str(req.workspace.parent)
    if req.base_url or not req.agent.live:
        env.pop(req.key_env, None)
    if req.base_url:
        env.update(
            DEEPSEEK_BASE_URL=req.base_url, DEEPSEEK_API_KEY=req.token, DEEPSEEK_MODEL=req.model
        )
        for name in ("NO_PROXY", "no_proxy"):
            env[name] = env.get(name, "") + ",127.0.0.1,localhost"
    if scripted:
        env.pop("DEEPSEEK_API_KEY", None)
    if req.base_url and not scripted:
        code, raw = host_call(req, root, env)
    else:
        if req.agent.mode == "planned_dag":
            raise InfrastructureError("planned_dag requires the metered host")
        if req.source_root:
            env = _pinned_env(env)
            env.pop("OPEN_SANDBOX_API_KEY", None)
        code, raw = invoke(argv, req.scratch, req.timeout, env)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise InfrastructureError(f"Atlas CLI: no valid receipt (exit {code})") from exc
    if req.agent.mode == "planned_dag":
        if code or not isinstance(data, dict):
            raise InfrastructureError("Atlas graph host failed")
        return graph_response(req, root, data)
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
    from ..trace import atlas_spans

    req.spans.extend(atlas_spans(session))
    if not scripted and (session.get("isolation") != "sandbox" or info.model != req.model):
        raise InfrastructureError("Atlas model or isolation mismatch")
    if code != 0 or data.get("status") != "COMPLETED" or session.get("status") != "succeeded":
        failure = str(data.get("failure_class") or "unknown").lower()
        if "budget" in failure:
            return Response(None, Execution.BUDGET, info, "atlas budget")
        if any(k in failure for k in ("sandbox", "preflight", "provider", "transport")):
            return Response(None, Execution.INFRA, info, "atlas provider or sandbox failure")
        if failure in {"main_max_turns", "invalid_final_output", "acceptance_failed"}:
            return Response(None, Execution.ERROR, info, "atlas: " + failure)
        return Response(None, Execution.ERROR, info, "atlas execution failed")
    # For live runs the Host seed is unchanged. Score the exported tree, never the seed.
    output: Path = run / "workspace" if scripted else session_path.parent / "workspace"
    if not output.is_dir():
        raise InfrastructureError("Atlas did not export the workspace")
    return Response(output, telemetry=info)
