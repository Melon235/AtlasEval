import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest
from typer.testing import CliRunner

from atlaseval import engine
from atlaseval.budget import account, reconcile, reserve
from atlaseval.cli import app
from atlaseval.config import load
from atlaseval.domain import GatewayConfig
from atlaseval.evidence import verify
from atlaseval.gateway import Ledger
from atlaseval.storage import read_json, write_json


@pytest.fixture(autouse=True)
def isolated_account(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(tmp_path / "ledger"))


def ledger(**options):
    return Ledger(
        GatewayConfig(
            **(
                dict(input_per_million=2, output_per_million=8, budget_account="test", run_cost=3)
                | options
            )
        )
    )


def test_init_once_and_strict_currency():
    with pytest.raises(ValueError, match="unknown"):
        account("test")
    runner = CliRunner()
    args = ["budget", "test", "--init", "10", "--spent", "1.50", "--provider", "offline"]
    r = runner.invoke(app, args)
    assert r.exit_code == 0 and json.loads(r.output)["remaining"] == 8.5
    assert runner.invoke(app, args).exit_code == 2
    for wrong in [dict(currency="USD"), dict(provider="openai"), dict(run_cost=9)]:
        with pytest.raises(ValueError), reserve(ledger(**wrong), "run"):
            pytest.fail("unexpected admission")
    assert account("test")["remaining"] == 8.5


def test_race_between_two_runs():
    account("test", limit=5, provider="offline")
    start = Barrier(2)
    denied = Event()

    def run():
        local = ledger()
        start.wait(timeout=10)
        try:
            with reserve(local, "race"):
                assert denied.wait(10)
                assert account("test")["reserved"] == 3
                local.spent = 0.75
                return True
        except ValueError as exc:
            assert "insufficient" in str(exc)
            denied.set()
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert sorted(results) == [False, True]
    assert account("test")["remaining"] == 4.25


def test_failed_run_and_missing_usage():
    account("test", limit=10, provider="offline")
    local = ledger()
    with pytest.raises(RuntimeError), reserve(local, "interrupted") as token:
        if os.name == "posix":
            with pytest.raises(ValueError, match="active"):
                reconcile("test", token, 0)
        local.spent = 0.2
        raise RuntimeError()
    assert account("test")["remaining"] == 9.8
    delayed = ledger()
    with reserve(delayed, "unknown") as token:
        delayed.spent = 0.1
        delayed.uncertain = True
    assert account("test")["reserved"] == 3
    with pytest.raises(ValueError, match="uncertain"), reserve(ledger(), "another"):
        pytest.fail()
    with pytest.raises(ValueError, match="below"):
        reconcile("test", token, 0)
    assert reconcile("test", token, 0.3)["remaining"] == 9.5
    with pytest.raises(ValueError, match="outstanding"):
        reconcile("test", token, 0.3)


@pytest.mark.skipif(os.name != "posix", reason="process exit check requires POSIX")
def test_process_exit_does_not_refund(tmp_path):
    account("test", limit=4, provider="offline")
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from atlaseval.budget import reserve
from atlaseval.domain import GatewayConfig
from atlaseval.gateway import Ledger
cfg=GatewayConfig(provider="offline",run_cost=3,budget_account="test",
                  input_per_million=2,output_per_million=8)
with reserve(Ledger(cfg),"crash"):
    os._exit(0)
""",
        ],
        check=True,
    )
    result = account("test")
    assert result["remaining"] == 1
    token = result["pending"][0]["id"]
    runner = CliRunner()
    args = ["reconcile", "test", token, "--charged", "0.5"]
    assert runner.invoke(app, args).exit_code == 2
    assert runner.invoke(app, args + ["--confirm-stopped"]).exit_code == 0
    assert account("test")["remaining"] == 3.5


def test_two_runs_share_account_and_verify_charges(tmp_path):
    account("test", limit=6, provider="offline")
    exp = load(Path("configs/study.yaml"))
    exp = exp.model_copy(
        update={"gateway": exp.gateway.model_copy(update={"budget_account": "test", "run_cost": 3})}
    )
    bills = []
    for _ in range(2):
        root = engine.execute(exp, tmp_path)
        _, _, grades = verify(root)
        assert any(g.receipt.service["request_profiles_sha256"] for g in grades)
        bills.append(read_json(root / "budget.json"))
    assert bills[0]["reservation_id"] != bills[1]["reservation_id"]
    assert account("test")["spent"] == pytest.approx(
        sum(b["spent_estimate"] for b in bills), abs=2e-10
    )
    write_json(root / "budget.json", dict(bills[-1], spent_estimate=0))
    with pytest.raises(ValueError, match="budget evidence"):
        verify(root)
