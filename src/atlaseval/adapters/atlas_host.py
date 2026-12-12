"""Run with the AtlasRuntime interpreter. The application CLI pins a different model."""

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit


def endpoint():
    raw = os.environ.get("OPEN_SANDBOX_ENDPOINT", "")
    url = urlsplit(raw if "://" in raw else "http://" + raw)
    if (
        url.scheme not in ("http", "https")
        or url.username is not None
        or url.password
        or not url.hostname
        or not url.port
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("OPEN_SANDBOX_ENDPOINT must be [http(s)://]host:port")
    return url.scheme, url.netloc


def options(payload):
    from atlasos.app.goal_sandbox import GoalSandboxOptions
    from atlasos.app.main_driven import SANDBOX_WORKSPACE_ROOT, GoalRunOptions
    from atlasos.app.service import (
        DEFAULT_BUDGET_TOKENS,
        DEFAULT_CHILD_MAX_TURNS,
        DEFAULT_MAIN_TURNS,
        DEFAULT_SANDBOX_IMAGE,
    )
    from atlasos.app.workspace import materialise, resolve_seed
    from atlasos.config import (
        AtlasConfig,
        ContextConfig,
        PlacementConfig,
        ProviderConfig,
        SandboxConfig,
        ToolsConfig,
    )
    from atlasos.delegation import DelegationConfig

    protocol, host = endpoint()
    workspace = Path(payload["workspace"])
    seed = resolve_seed(
        workspace.name, roots=(workspace.parent,), new_paths=tuple(payload.get("new_paths", []))
    )
    root = Path(payload["root"]) / ("app-" + uuid.uuid4().hex[:12])
    root.mkdir(parents=True)
    source = root / "workspace"
    materialise(seed, source)
    scope = tuple(
        sorted(
            set(seed.write_scope)
            | {
                path
                for path in payload.get("new_paths", [])
                if not any(d.endswith("/") and path.startswith(d) for d in seed.write_scope)
            }
        )
    )
    model = payload["model"]
    dynamic = payload["mode"] == "main_dynamic"
    workers = payload.get("workers", 2)
    image = os.environ.get("ATLASOS_SANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE)
    return GoalRunOptions(
        goal=payload["prompt"],
        runs_root=root,
        run_id="goal-" + root.name,
        workspace_root=source,
        config=AtlasConfig(
            provider=ProviderConfig(model=model),
            tools=ToolsConfig(mode="progressive"),
            context=ContextConfig(policy="upstream_default"),
            placement=PlacementConfig(policy="bypass"),
            sandbox=SandboxConfig(
                enabled=True, provider="opensandbox", endpoint=host, protocol=protocol, image=image
            ),
        ),
        delegation=DelegationConfig(
            enabled=dynamic,
            max_parallel_children=workers,
            max_children_per_call=workers,
            child_max_turns=DEFAULT_CHILD_MAX_TURNS,
        ),
        provider="deepseek",
        model=model,
        max_turns=DEFAULT_MAIN_TURNS,
        token_budget=payload.get("tokens") or DEFAULT_BUDGET_TOKENS,
        main_write_paths=scope,
        child_write_grants={"coding_worker": scope} if dynamic else {},
        sandbox=GoalSandboxOptions(
            provider="opensandbox",
            source_repo=source,
            image=image,
            workspace_root=SANDBOX_WORKSPACE_ROOT,
            require_real=True,
        ),
        preflight_profile="product",
    )


def main():
    payload = json.load(sys.stdin)
    if payload["mode"] == "planned_dag":
        from atlas_dag import run_graph

        print(json.dumps(asyncio.run(run_graph(payload, endpoint(), "--check" in sys.argv))))
        return
    from atlasos.app.live_preflight import run_live_preflight
    from atlasos.app.main_driven import run_goal

    opts = options(payload)
    if "--check" in sys.argv:
        checks = run_live_preflight(opts)
        print(json.dumps({k: checks[k] for k in ("status", "blocking_failures")}))
        return
    session = asyncio.run(run_goal(opts))
    print(
        json.dumps(
            {
                "run_id": opts.runs_root.name,
                "status": "COMPLETED" if session["status"] == "succeeded" else "FAILED",
                "failure_class": (session.get("failure") or {}).get("kind"),
            }
        )
    )


if __name__ == "__main__":
    main()
