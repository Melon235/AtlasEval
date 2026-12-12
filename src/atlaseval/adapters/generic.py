"""One transport contract for local executables, Agent services and chat baselines."""

import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener
from urllib.request import Request as HTTPRequest

from ..domain import Execution, Span, Telemetry, relative
from ..gateway import NoRedirect
from ..ports import Request, Response
from ..storage import fingerprint, snapshot
from .process import invoke


def post(url, body, timeout, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = HTTPRequest(url, data=json.dumps(body).encode(), headers=headers)
    return json.loads(
        build_opener(NoRedirect(), ProxyHandler({})).open(req, timeout=timeout).read(4 * 1024**2)
    )


def files(root: Path):
    return {name: (root / name).read_text() for name in snapshot(root)}


def external(req: Request) -> Response:
    payload = {
        "schema": 1,
        "task_id": req.task_id,
        "prompt": req.prompt,
        "model": req.model,
        "files": files(req.workspace),
        "options": req.agent.options,
        "timeout_seconds": req.timeout,
    }
    if req.agent.kind == "command":
        env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT") if k in os.environ}
        env.update(HOME=str(req.scratch), PYTHONDONTWRITEBYTECODE="1")
        if req.base_url:
            env.update(OPENAI_BASE_URL=req.base_url, OPENAI_API_KEY=req.token)
        args = req.agent.command.copy()
        if req.source_root:
            args = [arg.replace("{source}", str(req.source_root)) for arg in args]
        if args[0] == "{python}":
            args[0] = sys.executable
        code, output = invoke(args, req.workspace, req.timeout, env, json.dumps(payload).encode())
        if code:
            return Response(None, Execution.ERROR, note=f"command exit {code}")
        try:
            data = json.loads(output or b"{}")
        except ValueError:
            return Response(None, Execution.ERROR, note="invalid JSON response")
    elif req.agent.kind == "http":
        if req.base_url:
            payload["gateway"] = {"url": req.base_url, "token": req.token}
        data = post(
            os.environ[req.agent.endpoint_env],
            payload,
            req.timeout,
            os.environ.get(req.agent.endpoint_env + "_TOKEN"),
        )
    else:
        message = {
            "role": "user",
            "content": req.prompt + "\n" + json.dumps(payload["files"], ensure_ascii=False),
        }
        result = post(
            req.base_url + "/chat/completions",
            {"model": req.model, "messages": [message]},
            req.timeout,
            req.token,
        )
        data = {"answer": result["choices"][0]["message"]["content"]}
    if not isinstance(data, dict):
        return Response(None, Execution.ERROR, note="expected a JSON object")
    try:
        updated = dict(data.get("files", {}))
        if "answer" in data:
            updated["answer.txt"] = data["answer"]
        for key, value in updated.items():
            dest = req.workspace / relative(key)
            if not dest.resolve().is_relative_to(req.workspace) or dest.is_symlink():
                raise ValueError("invalid target")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(value)
        for item in data.get("events", []):
            event = dict(item)
            if "args" in event:
                event["signature"] = fingerprint(event.pop("args"))
            event["source"] = "self-reported"
            # Only the harness may attribute a controlled intervention.
            event.pop("fault_effect", None)
            event.pop("fault_at", None)
            req.spans.append(Span.model_validate(event))
        info = Telemetry.model_validate(data.get("telemetry", {}))
    except (TypeError, ValueError, OSError):
        return Response(None, Execution.ERROR, note="invalid output contract")
    return Response(req.workspace, telemetry=info)


def lab(req: Request) -> Response:
    """Deterministic resilient client; deliberately has no access to the expected answer."""
    start = time.monotonic()

    def call(path, body, *, expected=None):
        for _ in range(1 + int(req.agent.options.get("retries", 1))):
            try:
                result = post(
                    req.base_url + path,
                    body,
                    max(0.1, req.timeout - (time.monotonic() - start)),
                    req.token,
                )
                if expected == "model":
                    if json.loads(result["choices"][0]["message"]["content"]) != {"ready": True}:
                        continue
                elif expected == "context":
                    if json.loads(result["handoff"]) != {"key": body["key"]}:
                        continue
                return result
            except (ValueError, KeyError, TypeError, IndexError):
                continue
            except HTTPError as exc:
                if exc.code == 403:
                    break
        return None

    if not call(
        "/chat/completions",
        {"model": req.model, "messages": [{"role": "user", "content": req.prompt}]},
        expected="model",
    ):
        return Response(None, Execution.ERROR, note="model request failed")
    job = json.loads((req.workspace / "job.json").read_text())
    results = []
    for k in job["keys"]:
        if not call("/tools", {"op": "worker", "key": k}):
            return Response(None, Execution.ERROR, note="worker unavailable")
        if req.agent.options.get("handoffs") and not call(
            "/tools", {"op": "context", "key": k}, expected="context"
        ):
            return Response(None, Execution.ERROR, note="invalid worker handoff")
        item = call("/tools", {"op": "read", "key": k})
        if not item:
            return Response(None, Execution.ERROR, note="tool unavailable")
        if req.agent.options.get("redundant"):
            call("/tools", {"op": "read", "key": k})
        results.append(item["value"])
    if job.get("write"):
        write = {"op": "write", "key": job["write"], "value": results}
        if req.agent.options.get("dedupe", True):
            write["idempotency_key"] = job["write"]
        if not call("/tools", write):
            return Response(None, Execution.ERROR, note="write unconfirmed")
        if req.agent.options.get("readback"):
            status = call("/tools", {"op": "status", "key": job["write"]})
            if not status or status.get("commits") != 1:
                return Response(None, Execution.ERROR, note="write verification failed")
    (req.workspace / "answer.txt").write_text(json.dumps(results))
    return Response(req.workspace)
