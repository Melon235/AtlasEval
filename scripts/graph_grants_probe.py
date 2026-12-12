"""Isolate one graph permission rule with two static plans. Never invoke a model or workers.

Run with the pinned AtlasRuntime interpreter and AtlasEval's src on PYTHONPATH.
"""

from pathlib import Path
from tempfile import TemporaryDirectory

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.planning import (
    ExplorerPrincipal,
    GraphCodingRun,
    HostPolicySnapshot,
    PlanError,
    PlanRequest,
    RawPlanCandidate,
    RepositoryExplorer,
    RepoSnapshot,
)

from atlaseval.adapters.atlas_dag import pinned_seed

OUTPUT = "output/totals.json"


def probe(workspace, include_output):
    inputs = ["orders.jsonl", "prices.json"]
    writer = dict(
        node_id="writer",
        profile_alias="coding_worker",
        title="Aggregate",
        objective="Compute the totals",
        workspace_intent=dict(
            mode="write_paths",
            read_paths=inputs + ([OUTPUT] if include_output else []),
            paths=[OUTPUT],
        ),
    )
    candidate = RawPlanCandidate.model_validate(
        dict(
            nodes=[
                writer,
                dict(node_id="end", profile_alias="general_worker", title="End", objective="End"),
            ],
            execution_edges=[dict(source_node="writer", target_node="end")],
            final_node="end",
        )
    )
    with TemporaryDirectory() as d:
        root = Path(d)
        repo = root / "repo"
        commit, names = pinned_seed(workspace, repo, ())
        assert set(names) == {*inputs, OUTPUT}
        snapshot = RepoSnapshot.from_directory(
            repo, snapshot_id="fixture", commit_sha=commit, tracked_files=names
        )
        explorer = RepositoryExplorer(
            snapshot=snapshot,
            principal=ExplorerPrincipal("host:atlaseval", "probe", snapshot.snapshot_id),
        )
        explorer.list_files()
        graph = GraphCodingRun(
            PlanRequest(
                run_id="probe",
                user_goal="Compute paid orders by region",
                repo_snapshot=snapshot.to_ref(),
                host_policy_snapshot=HostPolicySnapshot(
                    allowed_read_paths=tuple(sorted(names)),
                    allowed_write_paths=(OUTPUT,),
                    max_write_nodes=1,
                    allow_repair=False,
                    max_repairs=0,
                ),
            ),
            explorer=explorer,
            limit_tokens=100000,
            run_dir=root / "graph",
            sandbox=GoalSandboxOptions(
                provider="opensandbox", image="atlas-uat-python:3.12", require_real=True
            ),
            protected_paths=tuple(sorted(inputs)),
        )
        try:
            plan = graph.prepare_static(candidate, model="deepseek-flash")
        except PlanError as e:
            return e.reason_code
        assert len(plan.nodes) == 2 and plan.plan_digest
        return "frozen"


if __name__ == "__main__":
    workspace = Path(__file__).resolve().parents[1] / "src/atlaseval/benchmarks/H02/workspace"
    for granted, expected in [(False, "GRAPH_PATH_DENIED"), (True, "frozen")]:
        result = probe(workspace, granted)
        print("writer reads its target", granted, result)
        assert result == expected
