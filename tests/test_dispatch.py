"""No external API, sandbox service or upstream benchmark package required."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from atlaseval.cli import app
from atlaseval.domain import Agent, GatewayConfig, Limits
from atlaseval.external import runners, workspace
from atlaseval.external.campaign import Campaign, load_campaign, schedule
from atlaseval.external.core import prepare
from atlaseval.external.dispatch import run, verify_run
from atlaseval.external.protocol import Scope, parse
from atlaseval.external.swe import SWEBench
from atlaseval.external.tau import TauBench
from atlaseval.storage import read_json, write_json

CONFIG = Path(__file__).resolve().parents[1] / "configs"
FIX = CONFIG / "benchmarks"
OFFLINE = GatewayConfig(provider="offline", input_per_million=0, output_per_million=0)
EDIT = """
import json,os,sys
p=json.load(sys.stdin)
assert "GOLD" not in str(p) and "HIDDEN" not in str(p)
assert p["files"]=={"total.py":"original\\n"}
assert "DEEPSEEK_API_KEY" not in os.environ
assert ".git" not in os.listdir()
print(json.dumps({"files":{"total.py":"fixed\\n","new.py":"added"}}))
"""
CHAT = """
import json,os,urllib.request
req=urllib.request.Request(os.environ["OPENAI_BASE_URL"]+"/chat/completions",
    data=json.dumps({"model":"override","messages":[{"role":"user","content":"hi"}]}).encode(),
    headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]})
with urllib.request.urlopen(req,timeout=8) as stream:
    assert json.load(stream)["model"]=="local-model"
"""


def command(name="demo", code=EDIT):
    return Agent(name=name, kind="command", command=["{python}", "-c", code])


def config(*agents, **kwargs):
    return Campaign(name="validation", agents=list(agents) or [command()], **kwargs)


def call(*args, expected=0):
    result = CliRunner().invoke(app, ["benchmark", *map(str, args)])
    assert result.exit_code == expected, (result.exception, result.stdout, result.stderr)
    return json.loads(result.stdout) if result.stdout else None


def scope(suite, samples=1):
    return Scope(
        suite=suite,
        revision="demo",
        split="all" if suite == "terminal-bench" else "test",
        domain="retail" if suite == "tau2-bench" else None,
        fixture=True,
        samples=samples,
    )


@pytest.fixture
def swe(tmp_path):
    repos = tmp_path / "repos"
    repo = repos / "local/demo"
    repo.mkdir(parents=True)

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=AtlasEval",
                "-c",
                "user.email=atlas@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=repo,
            text=True,
        ).strip()

    git("init", "-q", "--template=")
    (repo / "total.py").write_text("original\n")
    git("add", "total.py")
    git("commit", "-qm", "base")
    row = dict(
        instance_id="local__demo-1",
        repo="local/demo",
        base_commit=git("rev-parse", "HEAD"),
        problem_statement="Fix total.",
        version="1",
        patch="GOLD",
        test_patch="HIDDEN",
        FAIL_TO_PASS=["test_sum"],
        PASS_TO_PASS=[],
    )
    (repo / "total.py").write_text("UNCOMMITTED")
    (repo / "private.txt").write_text("HIDDEN")
    source = tmp_path / "data.json"
    write_json(source, [row])
    data = prepare(source, scope("swe-bench"), [], tmp_path / "pack")
    return data, source, repos


def test_pinned_checkout_and_pending_patch(tmp_path, swe, monkeypatch):
    data, source, repos = swe
    monkeypatch.setenv("DEEPSEEK_API_KEY", "DONT_FORWARD")
    cfg = config(command("z"), command("a"), jobs=2)
    out = tmp_path / "run"
    result = run(data, source, cfg, out, repos=repos, allow_command=True)
    assert result["pending"] == 2 and not result["complete"] and not result["scored"]
    assert (repos / "local/demo/total.py").read_text() == "UNCOMMITTED"
    pred = parse((out / "predictions/z.jsonl").read_bytes())
    assert pred["instance_id"] == "local__demo-1"
    assert "-original\n+fixed" in pred["model_patch"] and "+added" in pred["model_patch"]
    assert b"GOLD" not in (out / "report/report.html").read_bytes()
    assert "DONT_FORWARD" not in "".join(f.read_text() for f in out.rglob("*") if f.is_file())
    scores = read_json(out / "report/scores.json")
    assert scores["agents"]["a"]["resolved_fraction"] is None
    assert scores["comparisons"][0]["blocked"] == "incomplete"
    for line in (out / "report/trials.jsonl").read_bytes().splitlines():
        trial = parse(line)
        assert read_json(out / "records" / (trial["id"] + ".json"))["agent"] == trial["agent"]
    assert verify_run(data, cfg, out, result["seal_sha256"]) == result
    campaign = tmp_path / "campaign.yaml"
    write_json(campaign, cfg.model_dump(mode="json"))
    comparison = tmp_path / "comparison"
    args = [
        "reliability",
        out,
        "--pack",
        tmp_path / "pack",
        "--source",
        source,
        "--config",
        campaign,
    ]
    runner = CliRunner()
    cli = runner.invoke(app, list(map(str, [*args, "--out", comparison, "--fail-on-regression"])))
    assert cli.exit_code == 1, (cli.stderr, cli.exception)
    p = read_json(comparison / "summary.json")["comparisons"][0]
    assert p["excluded"] == ["local__demo-1"] and p["overall"]["delta"] is None
    assert "GOLD" not in (comparison / "report.html").read_text()
    assert "model_patch" not in (comparison / "trials.jsonl").read_text()
    judge_args = [
        "judge",
        out,
        "--pack",
        tmp_path / "pack",
        "--source",
        source,
        "--campaign",
        campaign,
    ]
    blind = tmp_path / "blind"
    assert runner.invoke(app, list(map(str, [*judge_args, "--out", blind]))).exit_code == 0
    req = read_json(blind / "request.json")
    assert all(x not in str(req) for x in ("GOLD", "HIDDEN", "private.txt", "local__demo-1"))
    assert len(req["items"]) == 1 and "+fixed" in req["items"][0]["files"]["submission.patch"]
    votes = tmp_path / "votes.json"
    write_json(
        votes,
        dict(
            evidence_sha256=req["evidence_sha256"],
            model="fixture",
            judgments=[dict(id=req["items"][0]["id"], verdict="pass", p_pass=1)],
        ),
    )
    report = tmp_path / "judge-report"
    res = runner.invoke(app, list(map(str, [*judge_args, "--out", report, "--response", votes])))
    assert res.exit_code == 0
    assert read_json(report / "summary.json")["overall"]["unknown"] == 2
    assert json.loads(res.stdout)["agreement"] is None
    cli = runner.invoke(app, list(map(str, [*args, "--verify", comparison])))
    assert cli.exit_code == 0
    with pytest.raises(FileExistsError):
        run(data, source, cfg, out, repos=repos, allow_command=True)


@pytest.mark.parametrize(
    "name",
    [
        "campaign.json",
        "records/X-000001.json",
        "predictions/demo.jsonl",
        "report/knowledge.jsonl",
        "seal.json",
    ],
)
def test_reject_tampering(tmp_path, swe, name):
    data, source, repos = swe
    out = tmp_path / "run"
    cfg = config()
    result = run(data, source, cfg, out, repos=repos, allow_command=True)
    with pytest.raises(ValueError, match="seal"):
        verify_run(data, cfg, out, "bad")
    with pytest.raises(ValueError, match="configuration"):
        verify_run(data, cfg.model_copy(update={"timeout_seconds": 42}), out)
    p = out / name
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError):
        verify_run(data, cfg, out, result["seal_sha256"])


@pytest.mark.parametrize(
    "layout",
    [
        "logs/evaluation/trial/results.json",
        "logs/run_evaluation/trial/results.json",
        "demo.trial.json",
    ],
)
@pytest.mark.parametrize("samples", [1, 3])
def test_grade_swe_native_report(tmp_path, swe, monkeypatch, layout, samples):
    data, source, repos = swe
    data = SWEBench().load(source, data.scope.model_copy(update={"samples": samples}), [])
    key = next(iter(data.cases))
    run_ids = []

    def harness(args, root, timeout, env, **kw):
        assert "-I" in args and SWEBench.runner in args and timeout == 73
        assert "DEEPSEEK_API_KEY" not in env and "OPENAI_API_KEY" not in env
        assert read_json(root / "instances.json")[0]["test_patch"] == "HIDDEN"
        prediction = parse((root / "predictions.jsonl").read_bytes())
        assert "fixed" in prediction["model_patch"]
        run_ids.append(args[args.index("--run_id") + 1])
        write_json(
            root
            / layout.replace("trial", args[args.index("--run_id") + 1]).replace(
                "demo.", prediction["model_name_or_path"] + "."
            ),
            dict(
                schema_version=2,
                total_instances=1,
                submitted_ids=[key],
                resolved_ids=[key],
                unresolved_ids=[],
                completed_ids=[key],
                empty_patch_ids=[],
                error_ids=[],
                incomplete_ids=[],
            ),
        )
        return 0, b""

    monkeypatch.setattr("atlaseval.external.dispatch.require_package", lambda *args: None)
    monkeypatch.setattr(workspace, "invoke", harness)
    monkeypatch.setattr("atlaseval.external.dispatch.shutil.which", lambda x: x)
    cfg = config(
        command("demo"), command("other"), jobs=2, grade_swe=True, verifier_timeout_seconds=73
    )
    out = tmp_path / "run"
    result = run(data, source, cfg, out, repos=repos, allow_command=True)
    assert result["complete"] and result["scored"] == len(set(run_ids)) == samples * 2
    if samples > 1:
        plan = read_json(out / "campaign.json")
        assert [s["agent"] for s in plan["slots"]] == [
            "demo",
            "other",
            "other",
            "demo",
            "demo",
            "other",
        ]
        for name in ("demo", "other"):
            for i in range(1, samples + 1):
                patch = parse((out / f"predictions/{name}.sample-{i:03d}.jsonl").read_bytes())
                assert patch["instance_id"] == key and patch["model_name_or_path"] == name
        assert verify_run(data, cfg, out, result["seal_sha256"]) == result
    assert read_json(out / "report/scores.json")["agents"]["demo"]["resolved_fraction"] == 1


def test_dry_run_and_cli_approval(tmp_path, swe):
    _, source, repos = swe
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump(config().model_dump()))
    pack = tmp_path / "pack"
    args = [pack, source, cfg]
    out = tmp_path / "run"
    planned = call("run", *args, "--dry-run", "--out", out)
    assert len(planned["slots"]) == 1 and "command" not in planned["agents"][0]
    call("run", *args, "--out", out, expected=2)
    call("run", *args, "--out", out, "--allow-command", expected=2)
    assert not out.exists()
    result = call(
        "run",
        *args,
        "--repo-root",
        repos,
        "--allow-command",
        "--out",
        out,
        "--require-complete",
        expected=1,
    )
    assert call("verify-run", *args, out, "--seal-sha256", result["seal_sha256"]) == result


def test_live_requires_price_reservation_and_both_gates(tmp_path, swe, monkeypatch):
    data, source, repos = swe
    cfg = load_campaign(CONFIG / "benchmark-swe.yaml")
    assert cfg.paid and cfg.gateway.thinking == "enabled" and cfg.agents[0].mode == "planned_dag"
    for key in ["run_cost", "budget_account", "input_per_million", "output_per_million"]:
        input = cfg.model_dump()
        input["gateway"].pop(key)
        with pytest.raises(ValueError):
            Campaign.model_validate(input)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for live in [False, True]:
        with pytest.raises(ValueError, match="live"):
            run(data, source, cfg, tmp_path / "paid", repos=repos, allow_command=True, live=live)
    assert not (tmp_path / "paid").exists()


def test_budget_or_no_gateway_evidence_is_unscored(tmp_path, swe):
    data, source, repos = swe
    capped = command("cap", CHAT * 2 + EDIT).model_copy(update={"limits": Limits(requests=1)})
    cfg = config(
        capped, command("unused"), command("ok", CHAT + EDIT), gateway=OFFLINE, model="local-model"
    )
    out = tmp_path / "run"
    result = run(data, source, cfg, out, repos=repos, allow_command=True)
    assert result["pending"] == 1
    statuses = [read_json(p)["status"] for p in sorted((out / "records").iterdir())]
    assert statuses == ["budget_exceeded", "infrastructure_error", "pending_verifier"]
    assert [x.name for x in (out / "predictions").iterdir()] == ["ok.jsonl"]
    stats = read_json(out / "report/scores.json")["agents"]
    assert stats["ok"]["usage"]["agent"]["requests"] == 1
    assert stats["cap"]["score"] is None


def test_timeout_does_not_submit_an_empty_patch(tmp_path, swe, monkeypatch):
    data, source, repos = swe

    def timeout(req):
        raise subprocess.TimeoutExpired("client", req.timeout)

    monkeypatch.setattr(runners, "perform", timeout)
    out = tmp_path / "run"
    result = run(data, source, config(), out, repos=repos, allow_command=True)
    assert result["pending"] == 0 and not list((out / "predictions").iterdir())
    assert read_json(out / "records/X-000001.json")["status"] == "timeout"


@pytest.fixture
def terminal(tmp_path):
    source = FIX / "terminal-bench"
    return prepare(source, scope("terminal-bench"), [], tmp_path / "terminal-pack"), source


def test_compatibility_and_preflight(tmp_path, terminal, swe, monkeypatch):
    data, source = terminal
    candidates = load_campaign(CONFIG / "benchmark-check.yaml")
    with pytest.raises(ValueError, match="grade_swe"):
        schedule(data, candidates)
    cfg = candidates.model_copy(update={"grade_swe": False})
    with pytest.raises(ValueError, match="native Terminal"):
        schedule(data, cfg)
    work = cfg.model_copy(update={"terminal_mode": "workspace"})
    matrix = schedule(data, work)
    assert matrix["lane"] == "terminal-workspace" and len(matrix["slots"]) == 3
    with pytest.raises(ValueError, match="terminal_preinstalled"):
        schedule(data, work.model_copy(update={"terminal_preinstalled": True}))
    with pytest.raises(ValueError, match="new_files"):
        schedule(data, work.model_copy(update={"new_files": {"other": ["new"]}}))
    with pytest.raises(ValueError):
        config(command("Foo"), command("foo"))
    with pytest.raises(ValueError):
        config(new_files={"sample": ["../bad"]})
    with pytest.raises(ValueError):
        config(Agent(name="unknown", kind="arbitrary-plugin"))
    with pytest.raises(ValueError):
        config(Agent(name="free", kind="harbor-nop"), gateway=OFFLINE, model="test")
    with pytest.raises(ValueError):
        config(Agent(name="q", kind="qwen"), gateway=OFFLINE, model="test")
    with pytest.raises(ValueError):
        config(Agent(name="a", kind="atlas"))
    dataset, task, repos = swe
    monkeypatch.setenv("SWE_BENCH_PYTHON", str(tmp_path / "absent"))
    with pytest.raises(ValueError, match="swebench"):
        run(
            dataset, task, config(grade_swe=True), tmp_path / "bad", repos=repos, allow_command=True
        )
    assert not (tmp_path / "bad").exists()


def test_native_vs_workspace_harbor_receipts(tmp_path, terminal, monkeypatch):
    data, source = terminal
    key, case = next(iter(data.cases.items()))
    monkeypatch.setattr("atlaseval.external.dispatch.shutil.which", lambda x: x)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private-provider")
    monkeypatch.setenv("OPEN_SANDBOX_API_KEY", "private-sandbox")

    def exchange(argv, root, timeout, env, callback):
        assert "DEEPSEEK_API_KEY" not in env and "OPEN_SANDBOX_API_KEY" not in env
        assert "--disable-verification" not in argv
        assert Path(argv[argv.index("--path") + 1]).name == key
        if callback:
            seed = root / "host/seed"
            seed.mkdir(parents=True)
            (seed / "input").write_text("public")
            assert callback(0, case.public)
            assert (root / "host/changes/total.txt").read_text() == "42"
            assert not (root / "host/changes/input").exists()
            agent = "atlaseval-workspace"
        else:
            agent = argv[argv.index("--agent") + 1]
        write_json(
            root / "jobs/trial/attempt/result.json",
            dict(
                agent_info={"name": agent, "version": "1"},
                trial_name="one",
                task_name=case.metadata["task_name"],
                task_checksum=case.digest,
                verifier_result={"rewards": {"reward": int(agent != "nop")}},
            ),
        )
        return root / "host"

    monkeypatch.setattr(runners, "exchange", exchange)
    controls = load_campaign(CONFIG / "benchmark-controls.yaml")
    result = run(data, source, controls, tmp_path / "control", allow_command=True)
    assert result["scored"] == 2
    assert read_json(tmp_path / "control/report/scores.json")["comparisons"][0]["delta"] == 1
    writer = command(
        code="""import json,sys
p=json.load(sys.stdin)
assert p["files"]=={"input":"public"}
print(json.dumps({"files":{"total.txt":"42"}}))"""
    )
    cfg = config(writer, terminal_mode="workspace", new_files={key: ["total.txt"]})
    result = run(data, source, cfg, tmp_path / "bridge", allow_command=True)
    assert result["complete"]
    assert read_json(tmp_path / "bridge/records/X-000001.json")["turns"] == 1
    assert "terminal-workspace" in (tmp_path / "bridge/report/report.html").read_text()


def test_tau_dialogue_isolation_and_dual_meter(tmp_path, monkeypatch):
    import shutil

    from atlaseval.adapters.generic import post

    source = tmp_path / "data/tau2/domains/retail"
    shutil.copytree(FIX / "retail", source)
    data = prepare(source, scope(TauBench.name), ["0"], tmp_path / "pack")
    monkeypatch.setattr("atlaseval.external.dispatch.require_package", lambda *args: None)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "do-not-forward")

    def exchange(argv, root, timeout, env, callback):
        assert "DEEPSEEK_API_KEY" not in env
        assert env["TAU2_DATA_DIR"] == str(tmp_path / "data")
        post(
            env["OPENAI_BASE_URL"] + "/chat/completions",
            {"model": "simulator", "messages": [{"role": "user", "content": "hidden"}]},
            4,
            env["OPENAI_API_KEY"],
        )
        visible = dict(
            messages=[{"role": "user", "content": "lookup order"}],
            tools=[{"type": "function", "function": {"name": "lookup"}}],
            policy="public",
            user_scenario="DO-NOT-SEND",
            reward_info={"reward": 1},
        )
        assert callback(0, visible) == {"tool": "lookup", "arguments": {}}
        visible["messages"].append({"role": "tool", "content": "found"})
        assert callback(1, visible) == {"message": "Done"}
        result = read_json(FIX / "results/alpha.json")
        result["info"]["num_trials"] = 1
        result["tasks"] = result["tasks"][:1]
        result["simulations"] = result["simulations"][:1]
        write_json(root / "host/result.json", result)
        return root / "host"

    monkeypatch.setattr(runners, "exchange", exchange)
    code = (
        CHAT
        + """
import sys
p=json.load(sys.stdin)
assert sorted(p['files'])==['turn.json']
assert all(t not in str(p) for t in ['DO-NOT-SEND','reward_info','demo-order'])
visible=json.loads(p['files']['turn.json'])
action={'message':'Done'} if len(visible['messages'])==2 else {'tool':'lookup','arguments':{}}
print(json.dumps({'files':{'action.json':json.dumps(action)}}))
"""
    )
    cfg = config(command(code=code), gateway=OFFLINE, model="local-model")
    out = tmp_path / "run"
    result = run(data, source, cfg, out, allow_command=True)
    assert result["complete"]
    stats = read_json(out / "report/scores.json")["agents"]["demo"]
    assert stats["pass_hat_k"] == {"1": 1} and stats["usage"]["agent"]["tokens"] == 28
    assert stats["usage"]["simulator"]["tokens"] == 14
    assert read_json(out / "records/X-000001.json")["turns"] == 2
    assert not any("DO-NOT-SEND" in p.read_text() for p in out.rglob("*") if p.is_file())


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"message": ""},
        {"message": "x", "tool": "bad"},
        {"tool": "unknown", "arguments": {}},
        {"tool": "lookup", "arguments": []},
        {"extra": "x", "message": "x"},
    ],
)
def test_only_visible_tau_tools(bad):
    with pytest.raises(ValueError):
        runners.action(json.dumps(bad), [{"function": {"name": "lookup"}}])


def test_handoff_protocol_without_harbor(tmp_path):
    script = Path(runners.__file__).with_name("handoff.py")
    code = """import runpy,sys
turn=runpy.run_path(sys.argv[1])["turn"]
assert turn(0,{"step":1})=="ok"
assert turn(1,{"step":2})=="ok"
"""
    seen = []

    def callback(index, payload):
        seen.append((index, payload["step"]))
        return "ok"

    runners.exchange(
        [sys.executable, "-I", "-c", code, str(script)],
        tmp_path,
        8,
        workspace.environment(tmp_path),
        callback,
    )
    assert seen == [(0, 1), (1, 2)]


def test_offline_planner_only_affects_mock_planner_calls():
    from atlaseval.gateway import Ledger, Meter

    cfg = GatewayConfig(
        provider="offline",
        input_per_million=0,
        output_per_million=0,
        thinking="enabled",
        reasoning_effort="high",
    )
    a = Agent(name="atlas", kind="atlas", mode="planned_dag")
    meter = Meter(Ledger(cfg), a, "deepseek-flash", 30)
    body = dict(
        messages=[{"role": "user", "content": "test"}],
        response_format={"type": "json_schema", "json_schema": {"schema": {}}},
    )
    code, raw = meter.chat(body)
    assert code == 200
    assert body["thinking"]["type"] == "enabled" and body["reasoning_effort"] == "high"
    content = json.loads(raw)["choices"][0]["message"]["content"]
    assert json.loads(content)["final_node"] == "final"
    code, raw = meter.chat(dict(messages=[{"role": "user", "content": "test"}]))
    assert json.loads(raw)["choices"][0]["message"]["content"] == "offline"
