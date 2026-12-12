"""Exercise real graph tool boundaries with deterministic responses, without model requests."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from anycode.types import LLMResponse, StreamEvent, TextBlock, TokenUsage, ToolUseBlock
from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.config import AtlasConfig, ProviderConfig, SandboxConfig
from atlasos.planning import (
    ExplorerPrincipal,
    GraphCodingRun,
    HostPolicySnapshot,
    PlanRequest,
    RawPlanCandidate,
    RepositoryExplorer,
    RepoSnapshot,
)

from atlaseval.adapters import atlas_diagnostics as diagnostics
from atlaseval.adapters.atlas import graph_spans
from atlaseval.adapters.atlas_dag import pinned_seed
from atlaseval.adapters.atlas_host import endpoint


class Worker:
    name = "synthetic"

    def __init__(self, node, script):
        self.node = node
        self.script = iter(script)
        self.step = 0

    async def chat(self, messages, options):
        self.step += 1
        call = next(self.script, None)
        label = self.node + str(self.step)
        item = (
            ToolUseBlock(id="c" + label, name=call[0], input=call[1])
            if call
            else TextBlock(text="Complete")
        )
        return LLMResponse(
            id="r" + label,
            content=[item],
            model=options.model,
            stop_reason="tool_use" if call else "end_turn",
            usage=TokenUsage(input_tokens=20, output_tokens=5),
        )

    async def stream(self, messages, options):
        yield StreamEvent(type="done", data=await self.chat(messages, options))


async def run(d, observe, retry, scenario):
    root = Path(d)
    workspace = root / "input"
    workspace.mkdir()
    for f in ["a.txt", "b.txt", "out.txt"]:
        (workspace / f).write_text("one line\n")
    repo = root / "repo"
    commit, names = pinned_seed(workspace, repo, ())
    snapshot = RepoSnapshot.from_directory(
        repo, snapshot_id="fixture", commit_sha=commit, tracked_files=names
    )
    run_id = "probe"
    explorer = RepositoryExplorer(
        snapshot=snapshot,
        principal=ExplorerPrincipal("host:atlaseval", run_id, snapshot.snapshot_id),
    )
    explorer.list_files()
    protocol, host = endpoint()
    image = os.environ.get("ATLASOS_SANDBOX_IMAGE", "atlas-uat-python:3.12")
    graph = GraphCodingRun(
        PlanRequest(
            run_id=run_id,
            user_goal="Read and update a file",
            repo_snapshot=snapshot.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=tuple(sorted(names)),
                allowed_write_paths=("out.txt",),
                max_write_nodes=1,
                allow_repair=False,
                max_repairs=0,
            ),
        ),
        explorer=explorer,
        limit_tokens=100000,
        run_dir=root / "graph",
        sandbox=GoalSandboxOptions(provider="opensandbox", image=image, require_real=True),
        config=AtlasConfig(
            provider=ProviderConfig(model="deepseek-flash"),
            sandbox=SandboxConfig(
                enabled=True, provider="opensandbox", endpoint=host, protocol=protocol, image=image
            ),
        ),
        protected_paths=("a.txt", "b.txt"),
    )
    candidate = RawPlanCandidate.model_validate(
        dict(
            nodes=[
                dict(
                    node_id="reader",
                    title="Read",
                    objective="Read",
                    profile_alias="research_worker",
                    workspace_intent=dict(mode="read_only", read_paths=["a.txt"], paths=[]),
                ),
                dict(
                    node_id="writer",
                    title="Write",
                    objective="Write",
                    profile_alias="coding_worker",
                    workspace_intent=dict(
                        mode="write_paths", read_paths=["out.txt"], paths=["out.txt"]
                    ),
                ),
                dict(
                    node_id="end",
                    title="End",
                    objective="Report results",
                    profile_alias="general_worker",
                ),
            ],
            execution_edges=[
                dict(source_node="reader", target_node="writer"),
                dict(source_node="writer", target_node="end"),
            ],
            final_node="end",
        )
    )
    plan = graph.prepare_static(candidate, model="deepseek-flash")
    reader = [
        ("file_read", {"path": "a.txt", "offset": "invalid"}),
        ("file_read", {"path": "b.txt"}),
        ("file_write", {"path": "a.txt", "content": "bad"}),
        ("file_read", {"path": "a.txt", "offset": 99}),
    ]
    expected = [
        "INVALID_ARGUMENT",
        "GRAPH_SCOPE_DENIED",
        "GRAPH_TOOL_NOT_GRANTED",
        "READ_OFFSET_RANGE",
    ]
    if scenario == "offset":
        reader = [("file_read", {"path": "a.txt"}), reader[-1]]
        expected = ["OK", "READ_OFFSET_RANGE"]
    if retry:
        reader.append(("file_read", {"path": "a.txt"}))
    script = {"reader": reader, "writer": [("file_write", {"path": "out.txt", "content": "new"})]}
    labels = {}

    def factory(node):
        adapter = Worker(node, script.get(node, ()))
        return diagnostics.ObservedWorker(adapter, node, labels) if observe else adapter

    result = await graph.execute(plan, worker_adapter_factory=factory)
    evidence, execution = result.sandbox, result.execution
    assert evidence["cleanup"] == "destroyed" and evidence["host_workspace"]["unchanged"]
    assert evidence["sandbox"]["network_probe"] == "PASS"
    assert execution.failure_code == (None if retry else "GRAPH_TOOL_FAILED")
    if observe:
        events, state = diagnostics.capture(root / "graph", plan, execution, evidence, labels)
        spans = list(graph_spans(events))
        actions = [s for s in spans if s.kind == "tool"]
        codes = [s.diagnostic_code for s in actions]
        print(
            json.dumps(
                dict(
                    scenario=scenario,
                    retry=retry,
                    coverage=state,
                    calls=codes,
                    outcome=execution.status,
                )
            ),
            flush=True,
        )
        assert state == "complete"
        assert codes == expected + (["OK", "OK"] if retry else [])
        for action in actions:
            tracked = action.diagnostic_code in {"INVALID_ARGUMENT", "READ_OFFSET_RANGE"}
            assert action.recovered is (retry if tracked else None)
        workers = {s.name: s.diagnostic_code for s in spans if s.kind == "worker"}
        assert workers == {
            "reader": "OK" if retry else "GRAPH_TOOL_FAILED",
            "writer": "OK" if retry else "BLOCKED_DEPENDENCY",
            "final": "OK" if retry else "BLOCKED_DEPENDENCY",
        }, workers
        assert not any(
            key in str(events) for key in ["a.txt", "b.txt", "out.txt", "creader", "rreader"]
        )
    return (
        execution.status,
        execution.failure_code,
        [(n.status, n.reason_code) for n in execution.nodes.values()],
        [(a["tool"], a["status"]) for a in evidence["actions"]],
        dict(result.seal.file_digests) if result.seal else None,
    )


async def main(scenario):
    for retry in (False, True):
        outcomes = []
        for enabled in (True, False):
            with TemporaryDirectory() as tmp:
                outcomes.append(await run(tmp, enabled, retry, scenario))
        assert outcomes[0] == outcomes[1]
        print("Identical outcomes and file digests with and without observation", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["mixed", "offset"], default="mixed")
    asyncio.run(main(parser.parse_args().scenario))
