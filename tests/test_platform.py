import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from atlaseval import atlasbench, engine, execution
from atlaseval.cli import app, load
from atlaseval.dashboard import build
from atlaseval.domain import Agent, Assertion, Case, Experiment
from atlaseval.experiments import combine, compare, history
from atlaseval.grading import assertion
from atlaseval.ports import Response
from atlaseval.report import render
from atlaseval.storage import read_json, write_json

CONFIG = Path(__file__).parents[1] / "configs"


def test_bench(tmp_path):
    exp = load(CONFIG / "bench.yaml")
    assert len(atlasbench.CATALOG) == 100 and len(exp.tasks) == 70
    root = engine.execute(exp, tmp_path)
    stats = render(root)["agents"]
    assert stats["reference"]["passed"] == 70 and stats["noop"]["failed"] == 70
    assert len(stats["reference"]["suites"]) == 4
    assert len(list(root.glob("trials/*/trace.jsonl"))) == 140


def test_interventions(tmp_path):
    exp = load(CONFIG / "reliability.yaml")
    assert len(set(exp.tasks) | set(load(CONFIG / "bench.yaml").tasks)) == 100
    root = engine.execute(exp, tmp_path)
    summary = render(root)
    stats = summary["agents"]
    assert stats["resilient"]["passed"] == 30
    assert stats["no-retry"]["passed"] == 15
    assert stats["unsafe-retry"]["passed"] == 27
    assert stats["unsafe-retry"]["diagnostics"]["duplicate_side_effect"] == 3
    assert stats["resilient"]["behavior"]["fault_recovery"] == {"n": 15, "mean": 1}
    assert stats["resilient"]["behavior"]["cache_hit"]["mean"] == pytest.approx(1 / 3)
    assert stats["resilient"]["currency"] == "CNY"
    assert summary["pareto"] == ["resilient"]
    assert read_json(root / "budget.json")["uncertain"] is False
    assert not any(atlasbench.service_checks("reliability01", {}).values())
    revision = engine.regrade(root, trust_local=True)
    assert render(root, revision) == summary


def test_curves(tmp_path):
    exp = load(CONFIG / "curves.yaml")
    root = engine.execute(exp, tmp_path)
    summary = render(root)
    assert len(summary["curves"]) == 2
    curve = summary["curves"]["lab-retries-1"]
    assert curve["points"][0][1] == 0 and curve["points"][-1][1] == 1
    assert 0 < curve["normalized_auc"] < 1
    assert all(r["unknown"] == 0 for r in summary["agents"].values())


def test_external_command_and_sealed_events(tmp_path):
    exp = load(CONFIG / "portable.yaml")
    with pytest.raises(ValueError, match="allow-command"):
        engine.execute(exp, tmp_path)
    root = engine.execute(exp, tmp_path, allow_command=True)
    assert render(root)["agents"]["local"]["passed"] == 2
    event = read_json(root / "trials/t00001/receipt.json")["trace"][1]
    assert (
        event["source"] == "self-reported" and len(event["signature"]) == 64 and "args" not in event
    )


def custom(a, **kw):
    return Experiment(
        name="casebook",
        tasks=["sample"],
        cases={
            "sample": Case(prompt="respond", assertions={"test": Assertion(expected="correct")})
        },
        agents=[a],
        verifier="trusted",
        **kw,
    )


def test_service_contract(tmp_path, monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(
                (
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                    self.headers["Authorization"],
                )
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"answer":"correct"}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("DEMO_URL", f"http://127.0.0.1:{server.server_port}")
            monkeypatch.setenv("DEMO_URL_TOKEN", "fake-service-secret")
            exp = custom(Agent(kind="http", name="endpoint", endpoint_env="DEMO_URL"))
            root = engine.execute(exp, tmp_path, allow_command=True)
            assert render(root)["agents"]["endpoint"]["passed"] == 1
            assert seen[0][1] == "Bearer fake-service-secret"
            assert "assertions" not in seen[0][0] and "correct" not in str(seen[0][0])
            assert not any(
                "fake-service-secret" in p.read_text() for p in root.rglob("*") if p.is_file()
            )
        finally:
            server.shutdown()
            worker.join()


def test_plugin_registration(tmp_path, monkeypatch):
    class Adapter:
        def load(self):
            def solve(req):
                (req.workspace / "answer.txt").write_text("correct")
                return Response(req.workspace)

            return solve

    monkeypatch.setattr(execution, "entry_points", lambda **kw: [Adapter()])
    exp = custom(Agent(kind="example", name="adapter"))
    with pytest.raises(ValueError, match="allow-command"):
        engine.execute(exp, tmp_path)
    root = engine.execute(exp, tmp_path, allow_command=True)
    assert render(root)["agents"]["adapter"]["passed"] == 1
    assert "example" not in engine.BACKENDS


def test_shards_history_gate(tmp_path, monkeypatch):
    runner = CliRunner()
    exp = load(CONFIG / "bench.yaml").model_copy(update={"tasks": ["long01", "context02"]})
    parts = [engine.execute(exp, tmp_path, shard=(i, 2)) for i in (1, 2)]
    with pytest.raises(ValueError, match="duplicated"):
        combine(parts[:1] * 2, tmp_path)
    root = combine(parts[::-1], tmp_path)
    merged = render(root)
    other = engine.execute(exp, tmp_path)
    assert render(other)["complete"] == merged["complete"]
    assert compare(root, other)["reference"]["pass_at_1"] == 0
    assert runner.invoke(app, ["compare", str(root), str(other), "--max-drop", "0"]).exit_code == 0
    worse = exp.model_copy(update={"agents": [Agent(kind="noop", name="reference")]})
    candidate = engine.execute(worse, tmp_path)
    render(candidate)
    # A different backend with the same label is not a regression measurement.
    assert (
        runner.invoke(app, ["compare", str(root), str(candidate), "--max-drop", "0.1"]).exit_code
        == 2
    )
    monkeypatch.setitem(engine.BACKENDS, "fixture", lambda req: Response(req.workspace))
    candidate = engine.execute(exp, tmp_path)
    assert (
        runner.invoke(app, ["compare", str(root), str(candidate), "--max-drop", "0.1"]).exit_code
        == 1
    )
    assert len(list(history(tmp_path))) == 6
    grade = other / "trials/t00001/grade.json"
    write_json(grade, {**read_json(grade), "reason": "</script><script>test</script>"})
    page = build(tmp_path).read_text()
    assert "</script><script>test" not in page and r"\u003c/script>" in page
    grade.unlink()
    render(other)
    with pytest.raises(ValueError, match="incomplete"):
        compare(root, other)
    submission = next(parts[0].glob("trials/*/submission"))
    (submission / "added").write_text("x")
    with pytest.raises(ValueError, match="modified"):
        combine(parts, tmp_path)


@pytest.mark.parametrize(
    ("text", "op", "expected", "result"),
    [
        ("1.024", "number", 1, True),
        ("1.2", "number", 1, False),
        ("true", "json", 1, False),
        ('{"x":1,"y":2}', "subset", {"x": 1}, True),
        ('{"x":1,"y":2}', "json", {"x": 1}, False),
        ("hello", "contains", "ell", True),
        ("", "sha256", "wrong", False),
    ],
)
def test_data_checks(tmp_path, text, op, expected, result):
    (tmp_path / "answer.txt").write_text(text)
    assert assertion(tmp_path, Assertion(op=op, expected=expected, tolerance=0.05)) is result


def test_guards(tmp_path, monkeypatch):
    with pytest.raises(ValidationError):
        Assertion(path="../private")
    with pytest.raises(ValidationError):
        Agent(kind="atlas", name="a", mode="main_dynamic", options={"workers": 5})
    exp = load(CONFIG / "pilot.yaml")
    assert exp.model == "deepseek-flash" and exp.gateway.run_cost == 90
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-used")
    monkeypatch.delenv("OPEN_SANDBOX_ENDPOINT", raising=False)
    with pytest.raises(ValueError, match="OPEN_SANDBOX_ENDPOINT"):
        engine.execute(exp, tmp_path, live=True)
    assert not list(tmp_path.iterdir())


def test_harbor_projection(tmp_path):
    from atlaseval.adapters.harbor import inspect_trials

    trial = tmp_path / "one"
    write_json(
        trial / "result.json",
        {
            "task_name": "project/build",
            "agent_info": {"name": "tester"},
            "config": {"secret": "never-export"},
            "agent_result": {"n_input_tokens": 2, "n_output_tokens": 3},
            "verifier_result": {"rewards": {"reward": 1}},
        },
    )
    write_json(
        trial / "agent/trajectory.json",
        {"steps": [{"tool_calls": [{"function_name": "read", "arguments": {"x": "private"}}]}]},
    )
    data = inspect_trials(tmp_path)
    assert "private" not in str(data) and "never-export" not in str(data)
    assert not data["independent_grading"]
    assert data["trials"][0]["upstream_rewards"] == {"reward": 1}
    assert data["trials"][0]["telemetry"]["tokens"] == 5
    assert data["trials"][0]["trace"][0]["source"] == "atif"


def test_chat_baseline_and_budget_observation(tmp_path):
    exp = Experiment(
        name="mock",
        tasks=["example"],
        cases={
            "example": Case(
                prompt="Reply offline", assertions={"reply": Assertion(expected="offline")}
            )
        },
        agents=[Agent(name="base", kind="chat")],
        verifier="trusted",
        gateway={"provider": "offline", "input_per_million": 1, "output_per_million": 2},
        model="demo",
    )
    root = engine.execute(exp, tmp_path)
    report = render(root)
    assert report["agents"]["base"]["passed"] == 1
    assert report["budget"]["known_cost"] == 0.000016 and report["budget"]["simulation"]
    assert report["agents"]["base"]["estimated_per_success"] == 0.000016
    assert "offline" not in (root / "trials/t00001/trace.jsonl").read_text()


def test_atlas_worker_status_and_sandbox_endpoint(monkeypatch):
    from atlaseval.adapters.atlas_host import endpoint
    from atlaseval.trace import atlas_spans

    monkeypatch.setenv("OPEN_SANDBOX_ENDPOINT", "https://example.invalid:8081")
    assert endpoint() == ("https", "example.invalid:8081")
    monkeypatch.setenv("OPEN_SANDBOX_ENDPOINT", "http://token@example.invalid:8081/path")
    with pytest.raises(ValueError):
        endpoint()
    worker = {
        "key": "stage",
        "started_offset_ms": 15,
        "finished_offset_ms": 35,
        "success": True,
        "status": "completed",
    }
    spans = list(atlas_spans({"delegation": {"batches": [{"children": [worker]}]}}))
    assert spans[0].status == "ok" and spans[0].duration_ms == 20


def test_measured_coverage_and_context(tmp_path):
    from atlaseval.domain import Grade, Task
    from atlaseval.trace import analyze

    args = [
        "{python}",
        "-c",
        """import json
print(json.dumps(dict(answer='correct',events=[
    dict(kind='context',name='read',status='ok',evidence=['A','B','A']),
    dict(kind='tool',name='find',status='invalid',args=[1]),
    dict(kind='tool',name='find',status='ok',args=[1]),
    dict(kind='tool',name='find',status='ok',args=[1])])))
""",
    ]
    exp = custom(Agent(name="support", kind="command", command=args))
    case = exp.cases["sample"].model_copy(update={"required_evidence": ["A", "B", "C"]})
    root = engine.execute(
        exp.model_copy(update={"cases": {"sample": case}}), tmp_path, allow_command=True
    )
    task = Task.model_validate(read_json(root / "manifest.json")["tasks"]["sample"])
    grade = Grade.model_validate(read_json(root / "trials/t00001/grade.json"))
    indicators = analyze(grade, task)["indicators"]
    assert indicators["evidence_coverage"] == pytest.approx(2 / 3)
    assert indicators["context_redundancy"] == pytest.approx(1 / 3)
    assert indicators["recovered_call"] == 1 and indicators["loop"] == 1


def test_dashboard_legacy_runs_without_package_version(tmp_path):
    exp = load(CONFIG / "bench.yaml").model_copy(update={"tasks": ["context01"]})
    root = engine.execute(exp, tmp_path)
    render(root)
    manifest = read_json(root / "manifest.json")
    del manifest["atlaseval_version"]
    manifest["schema"] = 1
    write_json(root / "manifest.json", manifest)
    assert next(history(tmp_path))["version"] == "unknown"
    assert build(tmp_path).is_file()
