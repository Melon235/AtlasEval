"""AtlasRuntime-side bridge to the same GraphCodingRun used by Workbench."""

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

if __package__:
    from . import atlas_diagnostics as diagnostics
else:  # atlas_host.py runs inside the separate AtlasRuntime interpreter.
    import atlas_diagnostics as diagnostics

READ_ONLY_HINT = (
    "For a read_only workspace_intent, declare files to read only in read_paths. "
    "Leave paths empty because it grants write access. Only a write_paths node may "
    "declare nonempty paths. The final node must leave both lists empty."
)

WRITER_READ_HINT = (
    'For each node with workspace_intent.mode="write_paths", list every write target '
    "in both workspace_intent.paths and that node's workspace_intent.read_paths, "
    "using only exact files the Host allows for both operations."
)
WRITER_HINT_SHA256 = hashlib.sha256(WRITER_READ_HINT.encode()).hexdigest()

# Project only well-known schema locations. In particular, Pydantic may include an
# untrusted, model-generated property name in the location of an extra field.
_PLAN_FIELDS = frozenset(
    "schema_version nodes node_id title objective profile_alias requested_capabilities "
    "workspace_intent mode paths read_paths output_ports output_protocol expected_deliverable "
    "evidence_handles port_name value_type description execution_edges source_node target_node "
    "context_bindings consumer_node input_slot source_kind expected_type evidence_id "
    "producer_node output_port required contract required_fields max_bytes final_node".split()
)


def safe_fields(paths):
    fields = []
    for path in paths:
        parts = re.findall(r"\w+|\[\]|\?", path) if isinstance(path, str) else path
        names = []
        for part in parts[:12]:
            key = str(part)
            if key in _PLAN_FIELDS:
                names.append(key)
            elif key == "[]" or re.fullmatch("[0-9]{1,3}", key):
                names.append("[]")
            else:
                names.append("?")
        field = ".".join(names) or "$"
        if field not in fields:
            fields.append(field)
        if len(fields) == 8:
            break
    return fields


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
    from anycode.types import TextBlock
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
    from atlasos.planning.planner import _parse_strict_candidate
    from pydantic import ValidationError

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
    repairs = payload.get("planner_repairs", 0)
    hint = payload.get("read_only_hint", False)
    writer_hint = payload.get("writer_read_hint", False)
    # Omit overrides on older pinned hosts. Explicit unsupported settings
    # must fail validation instead of silently evaluating a different policy.
    scheduler = {
        k: payload[k] for k in ("graph_coding_max_turns", "graph_turn_closeout") if k in payload
    }
    graph = GraphCodingRun(
        PlanRequest(
            run_id=run_id,
            user_goal=payload["prompt"].strip(),
            repo_snapshot=pin.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=tuple(sorted(names)),
                allowed_write_paths=writes,
                max_write_nodes=1,
                allow_repair=bool(repairs),
                max_repairs=repairs,
            ),
        ),
        explorer=explorer,
        limit_tokens=payload["tokens"] or DEFAULT_BUDGET_TOKENS,
        run_dir=root / "graph",
        config=AtlasConfig(
            **({"scheduler": scheduler} if scheduler else {}),
            provider=ProviderConfig(model=model),
            sandbox=SandboxConfig(
                enabled=True, provider="opensandbox", endpoint=host, protocol=protocol, image=image
            ),
        ),
        sandbox=GoalSandboxOptions(provider="opensandbox", image=image, require_real=True),
        protected_paths=tuple(sorted(set(names) - set(writes))),
    )

    labels = {}

    targets, injected = {}, {}
    if payload.get("context_faults"):
        from atlasos.planning.json_handoff import required_json_producers
        from atlasos.planning.strict_json import MAX_JSON_BYTES, strict_json_loads

    class FaultWorker(DeepSeekAdapter):
        async def chat(self, messages, options, *, response_format=None):
            reply = await super().chat(messages, options, response_format=response_format)
            if reply.stop_reason != "end_turn" or self.node not in targets:
                return reply
            ordinal = targets.pop(self.node)
            if len(reply.content) != 1 or not isinstance(reply.content[0], TextBlock):
                return reply
            text = diagnostics.fenced(reply.content[0].text, strict_json_loads, MAX_JSON_BYTES)
            if text is None:
                return reply
            injected[self.node] = ordinal
            return reply.model_copy(update={"content": [TextBlock(text=text)]})

    def adapter(node):
        cls = FaultWorker if node in targets else DeepSeekAdapter
        worker = cls.from_env(
            env=os.environ, model=model, max_retries=0, require_reported_usage=True
        )
        if cls is FaultWorker:
            worker.node = node
        return diagnostics.ObservedWorker(worker, node, labels)

    meta = {"staged_outputs": list(outputs), "planner_attempts": 0, "planner_hint_sent": False}

    class DiagnosticPlanner(DeepSeekAdapter):
        schema_fields = None

        async def chat(self, messages, options, *, response_format=None):
            from atlasos.planning import RawPlanCandidate

            if hint:
                options = options.model_copy(
                    update={"system_prompt": (options.system_prompt or "") + "\n" + READ_ONLY_HINT}
                )
                meta["planner_hint_sent"] = True
            if writer_hint:
                options = options.model_copy(
                    update={
                        "system_prompt": (options.system_prompt or "") + "\n" + WRITER_READ_HINT
                    }
                )
                meta["writer_read_hint_sha256"] = WRITER_HINT_SHA256
            meta["writer_read_hint_sent"] = writer_hint
            meta["planner_attempts"] += 1

            reply = await super().chat(messages, options, response_format=response_format)
            text = "\n".join(b.text for b in reply.content if isinstance(b, TextBlock) and b.text)
            # Mirror this pinned runtime's strict parser for diagnostics. The runtime
            # alone determines eligibility, retry policy, validation and execution.
            candidate, issue, _ = _parse_strict_candidate(text)
            meta["plan_schema_valid"] = candidate is not None
            meta["writer_target_count"] = (
                sum(
                    len(set(n.workspace_intent.paths))
                    for n in candidate.nodes
                    if n.workspace_intent.mode == "write_paths"
                )
                if candidate is not None
                else None
            )
            # A count of literal pairs, never file names or a replacement for Host decisions.
            meta["writer_targets_without_read"] = (
                sum(
                    len(set(n.workspace_intent.paths) - set(n.workspace_intent.read_paths))
                    for n in candidate.nodes
                    if n.workspace_intent.mode == "write_paths"
                )
                if candidate is not None
                else None
            )
            self.schema_fields = None
            if issue == "SCHEMA_INVALID":
                try:
                    RawPlanCandidate.model_validate_json(text, strict=True)
                except ValidationError as exc:
                    self.schema_fields = safe_fields(
                        e["loc"] for e in exc.errors(include_input=False, include_context=False)
                    )
            if meta["planner_attempts"] == 1:
                meta.update(first_plan_error=issue, first_plan_error_fields=self.schema_fields)
            return reply

    planner = DiagnosticPlanner.from_env(
        env=os.environ, model=model, max_retries=0, require_reported_usage=True
    )
    if check:
        return {"status": "READY", "blocking_failures": []}
    result = {"mode": "planned_dag", "model": model, "graph": meta, "status": "FAILED"}
    try:
        async with asyncio.timeout(max(1, payload["timeout"] - 10)):
            plan = await graph.prepare_planned(
                planner_adapter=planner,
                model=model,
                planner_config=PlannerConfig(model=model, max_tokens=8192, max_repairs=repairs),
            )
            meta.update(
                plan_digest=plan.plan_digest,
                planned_nodes=len(plan.nodes),
                plan_edges=len(plan.scheduler_edges),
                plan_waves=len({n.wave_level for n in plan.nodes}),
            )
            if payload.get("context_faults"):
                required = required_json_producers(plan)
                producers = [
                    n.node_id
                    for n in sorted(plan.nodes, key=lambda n: n.wave_level)
                    if n.node_id in required
                ]
                targets.update(
                    {
                        node: i
                        for i, node in enumerate(producers, 1)
                        if i in payload["context_faults"]
                    }
                )
            outcome = await graph.execute(plan, worker_adapter_factory=adapter)
    except TimeoutError:
        return {**result, "failure": "DEADLINE"}
    except PlanError as error:
        meta["graph_rejection"] = diagnostics.rejection(error)
        report = getattr(error, "report", None)
        if report is not None:
            meta["plan_error_fields"] = safe_fields(d.field_path for d in report.diagnostics)
        elif error.reason_code == "SCHEMA_INVALID":
            meta["plan_error_fields"] = planner.schema_fields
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
    result["observations"], meta["graph_observation"] = diagnostics.capture(
        root / "graph", plan, execution, evidence, labels, injected
    )
    meta.update(
        json_handoff=diagnostics.handoff_counts(evidence),
        plan_execution_ok=execution.status == "succeeded",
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
