"""Offline adapter contracts and import failures, using only synthetic data."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from atlaseval.cli import app
from atlaseval.external.core import adapter, analyze, artifacts, pack_id, plan, prepare, reopen
from atlaseval.external.protocol import Options, Scope, check_files, parse, save_new
from atlaseval.external.swe import predictions
from atlaseval.storage import read_json, sha, write_json

FIX = Path(__file__).resolve().parents[1] / "configs/benchmarks"
ALPHA = FIX / "results/alpha.json"
BETA = FIX / "results/beta.json"


def scope(name, n=1):
    return Scope(
        suite=name,
        revision="fixture-1",
        split=adapter(name).default_split,
        domain="retail" if name == "tau2-bench" else None,
        samples=n,
        fixture=True,
    )


def invoke(*args, exit_code=0):
    res = CliRunner().invoke(app, ["benchmark", *map(str, args)])
    assert res.exit_code == exit_code, (res.stdout, res.stderr, res.exception)
    if res.stdout:
        return json.loads(res.stdout)


@pytest.fixture
def swe(tmp_path):
    rows = [
        dict(
            instance_id=f"owner__example-{i}",
            repo="owner/example",
            base_commit="a" * 40,
            version="0.1",
            problem_statement="Add integer totals.",
            hints_text="private-hint",
            patch="gold-patch",
            test_patch="hidden-test",
            FAIL_TO_PASS='["test_sum"]',
            PASS_TO_PASS=["test_regression"],
        )
        for i in range(1, 7)
    ]
    path = tmp_path / "tasks.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    data = prepare(path, scope("swe-bench"), [], tmp_path / "pack")
    a, b, c, d, e, f = data.cases
    report = dict(
        schema_version=2,
        total_instances=6,
        submitted_ids=[a, b, c, d, e],
        resolved_ids=[a],
        unresolved_ids=[b, c],
        completed_ids=[a, b, c],
        infra_failure_ids=[b],
        empty_patch_ids=[d],
        error_ids=[e],
        incomplete_ids=[f],
    )
    return path, data, report


def test_swe_export_and_plan(tmp_path, swe):
    path, data, _ = swe
    pack = tmp_path / "pack"
    contents = b"".join(p.read_bytes() for p in pack.iterdir())
    assert b"gold-patch" not in contents and b"hidden-test" not in contents
    assert b"private-hint" not in contents and b"Add integer totals" in contents
    patches = tmp_path / "patches"
    patches.mkdir()
    with pytest.raises(ValueError, match="exactly one"):
        predictions(data, patches, "agent", tmp_path / "export")
    for i, key in enumerate(data.cases):
        (patches / f"{key}.patch").write_text("diff --git example\n" if i else "")
    invoke("predictions", pack, path, patches, "--agent", "agent", "--out", tmp_path / "export")
    output = tmp_path / "export/predictions.jsonl"
    rows = [parse(r) for r in output.read_bytes().splitlines()]
    assert rows[0] == dict(
        instance_id=next(iter(data.cases)), model_name_or_path="agent", model_patch=""
    )
    args = invoke(
        "plan", pack, path, "--agent", "agent", "--run-id", "demo", "--predictions", output
    )
    assert not args["executed"] and not args["budget_enforced"]
    assert args["argv"][-6:] == list(data.cases)
    with pytest.raises(ValueError, match="mismatch"):
        plan(data, path, Options("demo", "other", predictions=output))
    with pytest.raises(FileExistsError):
        predictions(data, patches, "agent", tmp_path / "export")


def test_swe_resolution_and_coverage(tmp_path, swe):
    _, data, report = swe
    dest = tmp_path / "results.json"
    write_json(dest, report)
    summary, rows = analyze(data, [f"agent={dest}"])
    stats = summary["agents"]["agent"]
    assert stats["resolved_fraction"] == 1 / 6
    assert stats["score"] is None and stats["observed_mean"] == 1 / 3
    assert [r["reward"] for r in rows] == [1, None, 0, 0, None, None]
    assert [r["reason"] for r in rows] == [
        "resolved",
        "infra_failure",
        "unresolved",
        "empty_patch",
        "error",
        "missing",
    ]
    assert stats["received"] == 5 and stats["scored"] == 3
    assert not summary["independent_grading"] and not summary["official_submission"]


@pytest.mark.parametrize(
    "change",
    [
        {"resolved_ids": ["owner__example-1", "owner__example-1"]},
        {"resolved_ids": ["owner__example-2"]},
        {"incomplete_ids": ["unknown"]},
        {"completed_ids": []},
        {"infra_failure_ids": ["owner__example-1"]},
        {"resolved_instances": 2},
        {"schema_version": 99},
    ],
)
def test_reject_swe_conflicts(tmp_path, swe, change):
    _, data, report = swe
    path = tmp_path / "results.json"
    write_json(path, {**report, **change})
    with pytest.raises(ValueError):
        analyze(data, [f"x={path}"])


def test_reject_unsafe_and_incomplete_tasks(tmp_path, swe):
    path, _, _ = swe
    row = parse(path.read_text().splitlines()[0])
    for change in (
        dict(instance_id="../task"),
        dict(repo="../example"),
        dict(base_commit="HEAD"),
        dict(FAIL_TO_PASS=[]),
        dict(PASS_TO_PASS={}),
        dict(test_patch=""),
    ):
        write_json(tmp_path / "x.json", [{**row, **change}])
        with pytest.raises(ValueError):
            adapter("swe-bench").load(tmp_path / "x.json", scope("swe-bench"), [])
    repeated = adapter("swe-bench").load(path, scope("swe-bench", 2), [])
    with pytest.raises(ValueError, match="one prediction"):
        plan(repeated, path, Options("test", "agent"))
    with pytest.raises(ValueError, match="one prediction"):
        analyze(repeated, [f"agent={path}"])
    with pytest.raises(ValueError, match="one prediction"):
        predictions(repeated, tmp_path, "agent", tmp_path / "out")
    with pytest.raises(ValueError, match="duplicate"):
        parse('{"reward":1,"reward":0}')


@pytest.fixture
def terminal(tmp_path):
    source = tmp_path / "tasks"
    shutil.copytree(FIX / "terminal-bench", source)
    data = prepare(source, scope("terminal-bench", 2), [], tmp_path / "pack")
    case = data.cases["write-total"]
    row = dict(
        task_name=case.metadata["task_name"],
        task_checksum=case.digest,
        trial_name="trial-1",
        agent_info={"name": "a", "version": "1.0"},
        verifier_result={"rewards": {"reward": 1}},
    )
    job = tmp_path / "job"
    write_json(job / "result.json", {"summary": "ignore job summary"})
    write_json(job / "trial-1/result.json", row)
    return source, data, row, job


def test_harbor_import_and_dirhash(terminal):
    source, data, row, job = terminal
    # Cross-checked with Harbor 0.28 Task.checksum on our fixture.
    assert (
        row["task_checksum"] == "e11374d76ce1d05e8c6050a86a5fd8dd4d041fd65288c8101f5fd89ad3c4845a"
    )
    args = plan(data, source, Options("test", "nop"))["argv"]
    assert args[args.index("--n-samples") + 1] == "2" and "--disable-verification" not in args
    assert args[-2:] == ["--include-task-name", "write-total"]
    report, rows = analyze(data, [f"a={job}"])
    assert rows[-1]["reason"] == "missing" and not report["complete"]
    write_json(
        job / "trial-2/result.json",
        {**row, "trial_name": "trial-2", "verifier_result": {"rewards": {"reward": 0}}},
    )
    report, _ = analyze(data, [f"a={job}"])
    assert report["agents"]["a"]["score"] == 0.5
    write_json(
        job / "trial-2/result.json",
        {
            **row,
            "trial_name": "trial-2",
            "exception_info": {
                "exception_type": "AgentTimeoutError",
                "exception_message": "private",
            },
        },
    )
    report, files = artifacts(data, [f"a={job}"])
    assert report["agents"]["a"]["score"] is None
    assert b"agent_timeout" in files["trials.jsonl"] and b"private" not in b"".join(files.values())


@pytest.mark.parametrize(
    "change",
    [
        dict(task_name="other"),
        dict(task_checksum="bad"),
        dict(trial_name="trial-1"),
        dict(agent_info={"name": "different"}),
        dict(verifier_result={"rewards": {"accuracy": 1}}),
        dict(verifier_result={"rewards": {"reward": True}}),
        dict(verifier_result={"rewards": {"reward": 1.5}}),
    ],
)
def test_bad_harbor_receipts(terminal, change):
    _, data, row, job = terminal
    write_json(job / "trial-2/result.json", {**row, "trial_name": "trial-2", **change})
    with pytest.raises(ValueError):
        analyze(data, [f"a={job}"])


def test_harbor_task_changes_and_links(tmp_path, terminal):
    source, _, _, _ = terminal
    test = source / "write-total/tests/test.sh"
    test.write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        reopen(tmp_path / "pack", source)
    (source / "write-total/alias").symlink_to(test)
    with pytest.raises(ValueError, match="link"):
        reopen(tmp_path / "pack", source)


@pytest.fixture
def tau(tmp_path):
    path = tmp_path / "data/tau2/domains/retail"
    shutil.copytree(FIX / "retail", path)
    data = prepare(path, scope("tau2-bench", 3), [], tmp_path / "pack")
    return data, path


def test_tau2_reliability_and_no_simulator_leaks(tmp_path, tau):
    data, source = tau
    inputs = [parse(r) for r in (tmp_path / "pack/agent-inputs.jsonl").read_bytes().splitlines()]
    assert inputs == [{"task_id": i, "domain": "retail"} for i in ("case-00001", "case-00002")]
    plan_args = plan(data, source, Options("demo", "llm_agent", "example/model", "example/user"))[
        "argv"
    ]
    assert plan_args[1] == f"TAU2_DATA_DIR={tmp_path / 'data'}"
    assert plan_args[plan_args.index("--task-ids") + 1 :][:2] == ["0", "1"]
    report, files = artifacts(data, [f"beta={BETA}", f"alpha={ALPHA}"])
    assert report["complete"]
    a, b = report["agents"].values()
    assert a["score"] == 0.75 and b["score"] == pytest.approx(5 / 6)
    assert a["pass_hat_k"] == {"1": pytest.approx(2 / 3), "2": 0.5, "3": 0.5}
    assert b["pass_hat_k"] == {"1": pytest.approx(5 / 6), "2": pytest.approx(2 / 3), "3": 0.5}
    pair = report["comparisons"][0]
    assert pair["delta"] == pytest.approx(1 / 12) and pair["right_wins"] == pair["left_wins"] == 1
    assert len(files["knowledge.jsonl"].splitlines()) == 2
    assert b"demo-order" not in b"".join(files.values())
    assert b"fixture_user" not in b"".join(files.values())
    assert b"<script" not in files["report.html"] and b"default-src 'none'" in files["report.html"]


@pytest.mark.parametrize(
    "change",
    [
        {"trial": -1},
        {"trial": True},
        {"trial": 3},
        {"trial": 1},
        {"id": "alpha-2"},
        {"task_id": "99"},
        {"reward_info": {"reward": -1}},
        {"reward_info": {"reward": "1"}},
        {"termination_reason": "other"},
    ],
)
def test_tau2_reject_conflicts(tmp_path, tau, change):
    data, _ = tau
    results = read_json(ALPHA)
    results["simulations"][0].update(change)
    dest = tmp_path / "result.json"
    write_json(dest, results)
    with pytest.raises(ValueError):
        analyze(data, [f"a={dest}"])


def test_tau2_compare_guard_and_native_identity(tmp_path, tau):
    data, _ = tau
    dest = tmp_path / "result.json"
    results = read_json(ALPHA)
    results["info"]["user_info"]["llm"] = "different"
    results["simulations"][1]["messages"] = [{"content": "SIMULATOR_SECRET"}]
    write_json(dest, results)
    summary, files = artifacts(data, [f"a={ALPHA}", f"b={dest}"])
    assert summary["comparisons"][0]["blocked"] == "different_conditions"
    assert b"SIMULATOR_SECRET" not in b"".join(files.values())
    results["info"]["user_info"]["llm"] = "example"
    results["simulations"][1]["termination_reason"] = "infrastructure_error"
    write_json(dest, results)
    report, _ = analyze(data, [f"a={ALPHA}", f"b={dest}"])
    assert report["comparisons"][0]["blocked"] == "incomplete"
    assert report["agents"]["b"]["scored"] == 5 and "pass_hat_k" not in report["agents"]["b"]
    results["tasks"][0]["evaluation_criteria"]["actions"][0]["arguments"] = {}
    write_json(dest, results)
    with pytest.raises(ValueError, match="scenario"):
        analyze(data, [f"b={dest}"])
    results["info"]["environment_info"]["domain_name"] = "airline"
    write_json(dest, results)
    with pytest.raises(ValueError, match="domain"):
        analyze(data, [f"b={dest}"])


def test_tau2_split_and_policy(tmp_path, tau):
    data, source = tau
    with pytest.raises(ValueError, match="unknown task"):
        prepare(source, data.scope, ["3"], tmp_path / "new")
    with pytest.raises(ValueError, match="duplicate"):
        prepare(source, data.scope, ["0", "0"], tmp_path / "new")
    (source / "policy.md").write_text("new policy")
    (source / "db.json").write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        reopen(tmp_path / "pack", source)
    data = prepare(source, data.scope, [], tmp_path / "new")
    result = read_json(ALPHA)
    result["info"]["environment_info"]["policy"] = "wrong policy"
    write_json(tmp_path / "policy.json", result)
    with pytest.raises(ValueError, match="policy"):
        analyze(data, [f"user={tmp_path / 'policy.json'}"])


def test_attach_receipts_and_rebuild(tmp_path, tau):
    data, source = tau
    pack = tmp_path / "pack"
    out = tmp_path / "report"
    args = [pack, source, "--result", f"x={ALPHA}", "--result", f"y={BETA}"]
    result = invoke("score", *args, "--out", out, "--require-complete")
    assert result["complete"] and result["scores_sha256"] == sha((out / "scores.json").read_bytes())
    verified = invoke(
        "verify",
        *args,
        "--report",
        out,
        "--manifest-sha256",
        pack_id(data),
        "--scores-sha256",
        result["scores_sha256"],
    )
    assert verified["verified_files"] == 5
    invoke("verify", *args, "--report", out, "--scores-sha256", "bad", exit_code=2)
    invoke("verify", pack, source, "--manifest-sha256", "bad", exit_code=2)
    invoke("verify", pack, source, "--report", out, exit_code=2)
    (out / "report.html").write_text("changed")
    invoke("verify", *args, "--report", out, exit_code=2)
    (pack / "agent-inputs.jsonl").write_text("changed")
    invoke("verify", pack, source, exit_code=2)


def test_cli_coverage_exit_and_missing_receipt_evidence(tmp_path, tau):
    data, source = tau
    results = read_json(ALPHA)
    results["simulations"] = []
    file = tmp_path / "empty.json"
    write_json(file, results)
    out = tmp_path / "report"
    result = invoke(
        "score",
        tmp_path / "pack",
        source,
        "--result",
        f"a={file}",
        "--require-complete",
        "--out",
        out,
        exit_code=1,
    )
    assert result["complete"] is False
    assert read_json(out / "scores.json")["agents"]["a"]["scored"] == 0
    results["timestamp"] = "changed"
    write_json(file, results)
    _, files = artifacts(data, [f"a={file}"])
    with pytest.raises(ValueError, match="changed"):
        check_files(out, files)
    with pytest.raises(FileExistsError):
        save_new(out, files)


def test_duplicate_agent_labels_and_receipts(tau):
    data, _ = tau
    with pytest.raises(ValueError):
        analyze(data, [f"x={ALPHA}", f"x={BETA}"])
    report, _ = analyze(data, [f"x={ALPHA}", f"y={ALPHA}"])
    assert report["comparisons"][0]["blocked"] == "same_receipt"
    with pytest.raises(ValueError):
        parse('{"reward": NaN}')


def test_telecom_private_task_keys_are_never_paths_or_prompts(tmp_path):
    source = tmp_path / "data/tau2/domains/telecom"
    key = "[sample_scenario]" + "private_path|" * 15 + "[PERSONA:None]"
    task = read_json(FIX / "retail/tasks.json")[0]
    task["id"] = key
    task["initial_state"] = {"initialization_actions": []}
    write_json(source / "tasks.json", [task])
    write_json(source / "split_tasks.json", {"test": [key]})
    selected = scope("tau2-bench").model_copy(update={"domain": "telecom"})
    data = prepare(source, selected, [key], tmp_path / "pack")
    public = (tmp_path / "pack/agent-inputs.jsonl").read_text()
    assert key not in public and "case-00001" in public
    assert key in plan(data, source, Options("r", "llm_agent", "a", "b"))["argv"]
    raw = read_json(ALPHA)
    raw["info"]["num_trials"] = 1
    raw["info"]["environment_info"]["domain_name"] = "telecom"
    raw["tasks"] = [task]
    raw["simulations"] = [{**raw["simulations"][0], "task_id": key}]
    path = tmp_path / "result.json"
    write_json(path, raw)
    report, files = artifacts(data, [f"agent={path}"])
    assert key.encode() not in b"".join(files.values())
    assert report["agents"]["agent"]["pass_hat_k"] == {"1": 1}
    raw["tasks"][0]["initial_state"] = None
    write_json(path, raw)
    with pytest.raises(ValueError, match="scenario"):
        analyze(data, [f"agent={path}"])


def test_external_claims_reference_only_their_own_trials(tau):
    data, _ = tau
    _, files = artifacts(data, [f"x={ALPHA}", f"y={BETA}"])
    rows = [parse(r) for r in files["trials.jsonl"].splitlines()]
    for line in files["knowledge.jsonl"].splitlines():
        fact = parse(line)
        assert fact["schema"] == "atlaseval.knowledge.v1" and fact["kind"] == "fact"
        assert fact["source"] == "external" and not fact["auto_apply"]
        assert fact["refs"] == [r["id"] for r in rows if r["agent"] == fact["agent"]]
        assert len(set(fact["refs"])) == 6
        assert fact["evidence_sha256"] == sha(files["trials.jsonl"])


@pytest.mark.parametrize(
    "config",
    [
        {"verifier": {"disable": True}},
        {"extra_instructions": ["changed"]},
        {"timeout_multiplier": 2},
    ],
)
def test_harbor_controls(terminal, config):
    _, data, row, job = terminal
    write_json(job / "trial-2/result.json", {**row, "trial_name": "trial-2", "config": config})
    with pytest.raises(ValueError):
        analyze(data, [f"a={job}"])


def test_more_than_planned_harbor_attempts(terminal):
    _, data, row, job = terminal
    for i in (2, 3):
        write_json(job / f"trial-{i}/result.json", {**row, "trial_name": f"trial-{i}"})
    with pytest.raises(ValueError, match="trial outside"):
        analyze(data, [f"agent={job}"])


def test_numeric_diagnostics_and_split_counts(tau, tmp_path):
    data, _ = tau
    raw = read_json(ALPHA)
    raw["info"]["num_trials"] = True
    path = tmp_path / "other.json"
    write_json(path, raw)
    with pytest.raises(ValueError, match="count"):
        analyze(data, [f"agent={path}"])
    with pytest.raises(ValueError, match="non-finite"):
        parse('{"reward": 1e500}')
    with pytest.raises(ValueError, match="unknown suite"):
        adapter("unsupported")
