"""Local-only deployment, budget and input contracts."""

import json
import stat

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from atlaseval.budget import account, inspect_account, reserve
from atlaseval.cli import app
from atlaseval.mcp_bench.client import Lab
from atlaseval.mcp_bench.live import ACCOUNT, new_meter, preflight
from atlaseval.mcp_bench.protocol import DEFAULT_HOST, DEFAULT_IP, ENV, read, validate_host
from atlaseval.mcp_bench.provision import initialize
from atlaseval.mcp_bench.suite import execute


def test_one_use_provision(tmp_path, monkeypatch):
    keys = tmp_path / "lab"
    details = initialize(keys)
    client = keys / "client"
    server = keys / "service"
    assert set(details) == {"version", "public_key", "session"}
    assert {p.name for p in client.iterdir()} == {"ca.pem", "settings.json", "token"}
    assert not (client / "signing.key").exists()
    for file in (server / "signing.key", server / "server.key", server / "token", client / "token"):
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    key = Ed25519PrivateKey.from_private_bytes((server / "signing.key").read_bytes())
    assert key.public_key().public_bytes_raw().hex() == details["public_key"]
    leaf = x509.load_pem_x509_certificate((server / "server.pem").read_bytes())
    leaf.verify_directly_issued_by(x509.load_pem_x509_certificate((client / "ca.pem").read_bytes()))
    alt = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert alt.get_values_for_type(x509.DNSName) == [DEFAULT_HOST]
    lab = Lab(client)
    assert lab.token not in json.dumps(details)
    monkeypatch.setenv(ENV, "original")
    import os

    with lab.credential():
        assert os.environ[ENV] == lab.token
        with lab.credential(invalid=True):
            assert os.environ[ENV] != lab.token
        assert os.environ[ENV] == lab.token
    assert os.environ[ENV] == "original"
    with pytest.raises(FileExistsError):
        initialize(keys)
    with pytest.raises(ValueError, match="client bundle"):
        Lab(server)


@pytest.mark.parametrize(
    "host,address,port",
    [
        ("localhost", DEFAULT_IP, 8443),
        ("bad.test/other", DEFAULT_IP, 8443),
        ("10.0.0.1", DEFAULT_IP, 8443),
        (DEFAULT_HOST, "127.0.0.1", 8443),
        (DEFAULT_HOST, "169.254.0.1", 8443),
        (DEFAULT_HOST, "1.1.1.1", 8443),
        (DEFAULT_HOST, "172.29.244.0/24", 8443),
        (DEFAULT_HOST, DEFAULT_IP, 0),
        (DEFAULT_HOST, DEFAULT_IP, 65536),
        ("https://name.test", DEFAULT_IP, 8443),
    ],
)
def test_private_services_only(host, address, port):
    with pytest.raises(ValueError):
        validate_host(host, address, port)


@pytest.mark.parametrize(
    "raw", [b'{"x":1,"x":2}', b"[]", b'{"n":NaN}', b'{"n":Infinity}', b" " * 8193]
)
def test_require_unambiguous_local_json(raw, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        read(path, 8192)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    base = tmp_path / "shared"
    monkeypatch.setenv("ATLAS_EVAL_BUDGET_DIR", str(base))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "not-a-provider-secret")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    return base


def test_live_check_is_read_only(isolated, monkeypatch):
    assert preflight()["blockers"] == ["missing_shared_account"]
    assert not isolated.exists()
    original = account(ACCOUNT, limit=90)
    runner = CliRunner()
    result = runner.invoke(app, ["mcp", "live-check"])
    assert result.exit_code == 0 and json.loads(result.stdout)["provider_requests"] == 0
    assert "not-a-provider-secret" not in result.output
    assert inspect_account(ACCOUNT) == original
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://other.test")
    assert preflight()["blockers"] == ["unsupported_provider_origin"]
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert "missing_provider_key" in preflight()["blockers"]


@pytest.mark.parametrize("issue", ["pending", "cap", "currency"])
def test_live_refuses_before_touching_the_fixture(isolated, tmp_path, issue):
    if issue == "pending":
        account(ACCOUNT, limit=90)
        ledger = new_meter().ledger
        with reserve(ledger, "incomplete"):
            ledger.uncertain = True
        expected = "unsettled_prior_usage"
    elif issue == "cap":
        account(ACCOUNT, limit=4)
        expected = "insufficient_shared_budget"
    else:
        account(ACCOUNT, limit=90, currency="USD")
        expected = "incompatible_shared_account"
    original = inspect_account(ACCOUNT)
    assert expected in preflight()["blockers"]
    target = tmp_path / "result"
    with pytest.raises(ValueError, match=expected):
        execute(tmp_path / "missing", target, deepseek=True)
    assert not target.exists()
    assert inspect_account(ACCOUNT) == original


def test_modes_and_sizes_rejected_before_any_run(tmp_path):
    for options in (
        {"deepseek": True, "simulate_provider": True},
        {"samples": 1},
        {"concurrency": 100},
    ):
        with pytest.raises(ValueError):
            execute(tmp_path / "unused", tmp_path / "out", **options)


def test_meter_socket_never_exposes_provider_key(monkeypatch, isolated):
    import http.client
    import socket
    import tempfile
    from pathlib import Path

    from atlaseval.gateway import mock_completion
    from atlaseval.mcp_bench.host_meter import host_meter
    from atlaseval.mcp_bench.simulation import LocalMeter

    def fixture_reply(self, body, ordinal):
        assert self.cfg.provider == "offline" and ordinal == 1
        return mock_completion(body)

    monkeypatch.setattr(LocalMeter, "offline_completion", fixture_reply)
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        with host_meter(root, session="test", live=False, enabled=True) as meter:
            token = (root / "meter.token").read_text()
            assert token == meter.key and token != "not-a-provider-secret"

            def post(path, value):
                with socket.socket(socket.AF_UNIX) as s:
                    s.settimeout(4)
                    s.connect(str(root / "meter.sock"))
                    conn = http.client.HTTPConnection("localhost")
                    conn.sock = s
                    conn.request(
                        "POST", path, json.dumps(value), {"Authorization": "Bearer " + token}
                    )
                    res = conn.getresponse()
                    return res.status, json.loads(res.read())

            assert post("/tools", {})[0] == 404
            assert (
                post(
                    "/v1/chat/completions", {"messages": [{"role": "user", "content": "fixture"}]}
                )[0]
                == 200
            )
            _, receipt = post("/finish", {})
            assert receipt["source"] == "offline" and receipt["cost_cny"] == 0
            assert receipt["settled"] and receipt["requests"] == receipt["reported"] == 1
            assert meter.closed
        assert not list(root.iterdir()) and not isolated.exists()


def test_meter_does_not_launch_when_prior_charge_uncertain(tmp_path, isolated):
    from atlaseval.mcp_bench.host_meter import host_meter

    account(ACCOUNT, limit=90)
    ledger = new_meter().ledger
    with reserve(ledger, "prior"):
        ledger.uncertain = True
    with (
        pytest.raises(ValueError, match="unsettled_prior_usage"),
        host_meter(tmp_path, session="test", live=True, enabled=True),
    ):
        pytest.fail("must not start")
    assert not (tmp_path / "meter.sock").exists() and not (tmp_path / "meter.token").exists()


def test_reference_checks_a_public_result_not_an_echo():
    from atlaseval.mcp_bench.reference import QUERY, valid_reply

    assert valid_reply(
        "https://learn.microsoft.com/en-us/azure/azure-functions/functions-triggers-bindings"
    )
    assert not valid_reply(QUERY)
    assert not valid_reply("https://learn.microsoft.com.example.test/azure/azure-functions/trigger")
