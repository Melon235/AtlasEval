"""AtlasRuntime-side bridge to the same GraphCodingRun used by Workbench."""

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path


def pinned_seed(workspace, repo, outputs):
    """Build a fresh local Git history containing only the public task and empty new targets."""
    shutil.copytree(workspace, repo)
    for path in outputs:
        if Path(path).is_absolute() or ".." in Path(path).parts or ".git" in Path(path).parts:
            raise ValueError("invalid output path")
        target = repo / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.touch(exist_ok=False)
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
    }

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, env=env, timeout=20)

    git("init", "-q", "--template=")
    git("add", "-f", "--", ".")
    git(
        "-c",
        "user.name=AtlasEval",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "Public task",
    )
    return git("rev-parse", "HEAD").decode().strip(), git("ls-files", "-z").decode().split("\0")[
        :-1
    ]


def export_seal(workspace, target, seal, writes):
    """Merge only changed, verified files into a clean copy. The private Git tree stays behind."""
    shutil.copytree(workspace, target)
    if seal is None:
        return
    digests = dict(seal.file_digests)
    for name in seal.changed_paths:
        if name not in writes or ".." in Path(name).parts or Path(name).is_absolute():
            raise ValueError("graph path not granted")
        source = seal.candidate_root / name
        if source.is_symlink() or not source.is_file():
            raise ValueError("unsealed file")
        raw = source.read_bytes()
        if digests.get(name) != "sha256:" + hashlib.sha256(raw).hexdigest():
            raise ValueError("seal mismatch")
        dest = target / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(raw)


async def run_graph(payload, address, check):
    from atlasos.app.goal_sandbox import GoalSandboxOptions
    from atlasos.app.service import DEFAULT_BUDGET_TOKENS, DEFAULT_SANDBOX_IMAGE
    from atlasos.config import AtlasConfig, ProviderConfig, SandboxConfig
    from atlasos.integrations.deepseek import DeepSeekAdapter
    from atlasos.planning import (
        ExplorerPrincipal,
        GraphCodingRun,
        HostPolicySnapshot,
        PlanError,
        PlannerConfig,
        PlanRequest,
        RepositoryExplorer,
        RepoSnapshot,
    )

    root = Path(payload["root"])
    root.mkdir(parents=True)
    seed = Path(payload["workspace"])
    repo = root / "repo"
    writes = tuple(payload["write_paths"])
    outputs = tuple(payload["new_paths"])
    commit, names = pinned_seed(seed, repo, outputs)
    if not set(outputs) <= set(writes) <= set(names):
        raise ValueError("invalid graph fixture grants")
    pin = RepoSnapshot.from_directory(
        repo, snapshot_id="fixture", commit_sha=commit, tracked_files=names
    )
    run_id = "graph-" + os.urandom(8).hex()
    explorer = RepositoryExplorer(
        snapshot=pin, principal=ExplorerPrincipal("host:atlaseval", run_id, pin.snapshot_id)
    )
    explorer.list_files()
    model = payload["model"]
    image = os.getenv("ATLASOS_SANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE)
    protocol, host = address
    graph = GraphCodingRun(
        PlanRequest(
            run_id=run_id,
            user_goal=payload["prompt"].strip(),
            repo_snapshot=pin.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=tuple(sorted(names)),
                allowed_write_paths=writes,
                max_write_nodes=1,
            ),
        ),
        explorer=explorer,
        limit_tokens=payload["tokens"] or DEFAULT_BUDGET_TOKENS,
        run_dir=root / "graph",
        config=AtlasConfig(
            provider=ProviderConfig(model=model),
            sandbox=SandboxConfig(
                enabled=True, provider="opensandbox", endpoint=host, protocol=protocol, image=image
            ),
        ),
        sandbox=GoalSandboxOptions(provider="opensandbox", image=image, require_real=True),
        protected_paths=tuple(sorted(set(names) - set(writes))),
    )

    def adapter(_agent):
        return DeepSeekAdapter.from_env(
            env=os.environ, model=model, max_retries=0, require_reported_usage=True
        )

    planner = adapter("planner")
    if check:
        return {"status": "READY", "blocking_failures": []}
    meta = {"staged_outputs": list(outputs)}
    result = {"mode": "planned_dag", "model": model, "graph": meta, "status": "FAILED"}
    try:
        async with asyncio.timeout(max(1, payload["timeout"] - 10)):
            plan = await graph.prepare_planned(
                planner_adapter=planner,
                model=model,
                planner_config=PlannerConfig(model=model, max_tokens=8192),
            )
            meta.update(
                plan_digest=plan.plan_digest,
                planned_nodes=len(plan.nodes),
                plan_edges=len(plan.scheduler_edges),
                plan_waves=len({n.wave_level for n in plan.nodes}),
            )
            outcome = await graph.execute(plan, worker_adapter_factory=adapter)
    except TimeoutError:
        return {**result, "failure": "DEADLINE"}
    except PlanError as error:
        return {**result, "failure": str(error.reason_code)}
    evidence = outcome.sandbox
    execution = outcome.execution
    if (
        outcome.mode != "planned"
        or execution.run_id != run_id
        or execution.plan_digest != plan.plan_digest
        or evidence["plan_digest"] != plan.plan_digest
        or evidence["cleanup"] != "destroyed"
        or evidence["host_workspace"]["unchanged"] is not True
    ):
        raise ValueError("graph evidence mismatch")
    result["sandbox"] = evidence["sandbox"]
    meta.update(
        workers_started=sum(n.first_adapter_request is not None for n in execution.nodes.values()),
        workers_completed=sum(n.status == "completed" for n in execution.nodes.values()),
        sealed_changes=len(outcome.seal.changed_paths) if outcome.seal else 0,
    )
    result["tools"] = [
        a["tool"]
        for a in evidence["actions"]
        if a.get("tool") in {"file_read", "file_write", "file_edit"}
    ]
    if execution.status != "succeeded":
        reason = execution.failure_code or "EXECUTION_FAILED"
        return {
            **result,
            "failure": reason if re.fullmatch("[A-Z0-9_]{1,80}", reason) else "EXECUTION_FAILED",
        }
    export_seal(seed, root / "export", outcome.seal, writes)
    return {**result, "status": "COMPLETED"}
