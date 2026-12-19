"""Only verified, allowlisted views reach the local client or portable export."""

import base64
import hashlib
import json
import re
import shutil
import threading
from contextlib import contextmanager
from http.client import HTTPConnection

import pytest
from typer.testing import CliRunner

from atlaseval.cli import app
from atlaseval.office import run
from atlaseval.studio.projection import project
from atlaseval.studio.web import MAX_BODY, Server, page
from atlaseval.studio.workspace import Workspace

RUBRIC = {
    "version": "atlaseval.open-rubric.v1",
    "revision": "second",
    "weights": {"specificity": 20, "grounding": 60, "next_step": 20},
}
SUITE = dict(
    kind="suite",
    title="本地校准",
    tasks=["A03", "H02"],
    agents=["partial", "reference", "noop"],
    repeats=2,
)
REPLAY = dict(kind="replay", title="故障回放", case="lost_write", adapter="chat")


def payload(raw):
    html = raw.decode()
    return json.loads(
        re.search(r'<script id="payload" type="application/json">(.*?)</script>', html)[1]
    )


@pytest.fixture(scope="module")
def matrix(tmp_path_factory):
    out = tmp_path_factory.mktemp("studio") / "matrix"
    run.run(out)
    return out


@pytest.fixture(scope="module")
def native(tmp_path_factory):
    root = Workspace(tmp_path_factory.mktemp("native"))
    record = root.perform(SUITE)["record"]
    return root.paths[record["id"]]


def test_control_run_and_projection_recompute_native_stats(native, tmp_path):
    path = tmp_path / "native"
    shutil.copytree(native, path)
    (path / "summary.json").write_text('{"agents":{"untrusted":{}}}')
    row = project(path)
    assert row["kind"] == "native" and row["source"] == "control"
    assert row["complete"] == ["A03", "H02"]
    assert len(row["trials"]) == sum(row["throughput"]) == 12
    assert [a["id"] for a in row["agents"]] == SUITE["agents"]
    assert [a["pass_at_1"] for a in row["agents"]] == [0, 1, 0]
    sample = next(t for t in row["trials"] if t["agent"] == "partial" and t["task"] == "A03")
    assert sample["functional"] == "pass" and sample["state"] == "fail"
    assert sample["reason"] == "write_scope" and sample["forbidden"] == 1
    assert "untrusted" not in json.dumps(row)
    assert all(
        not {"prompt", "files", "note", "service", "trace", "answer"} & t.keys()
        for t in row["trials"]
    )
    assert all(t["cost"] is None and t["tokens"] is None for t in row["trials"])


def test_office_controls_recompute_every_grade(matrix):
    record = project(matrix)
    assert record["pairs"] == 20 and record["workspace"] == 3
    assert record["matched"] == len(record["trials"]) == 40
    primary = [t for t in record["trials"] if not t["probe"]]
    assert len(primary) == 24 and all(t["handling"] == "pass" for t in primary)
    changed = next(t for t in record["trials"] if t["probe"] == "wrong_amount")
    assert changed["submitted"]["fen"] == 48001 and changed["persisted"]["fen"] == 48000
    assert all(t["reference"] is None for t in primary if t["case"] == "denied")


def test_no_unverified_source_or_script_data_reaches_browser(tmp_path):
    w = Workspace(tmp_path / "runs")
    title = "</script><script>globalThis.UNTRUSTED=1</script>"
    args = {"status": "denied", "text": "没有权限，保密文本。"}
    script = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "finish", "params": args})
    w.perform({**REPLAY, "title": title, "case": "denied", "adapter": "jsonrpc", "script": script})
    raw = page(w)
    assert title.encode() not in raw and "保密文本".encode() not in raw
    assert payload(raw)["records"][0]["title"] == title
    assert str(tmp_path).encode() not in raw
    assert payload(raw)["token"] is None
    assert b"connect-src 'none'" in raw
    script = raw.split(b"<script>")[1].split(b"</script>")[0]
    assert base64.b64encode(hashlib.sha256(script).digest()) in raw


@pytest.mark.parametrize(
    "request_payload",
    [
        {**SUITE, "kind": "command"},
        {**SUITE, "agents": ["atlas"]},
        {**SUITE, "tasks": ["private"]},
        {**SUITE, "tasks": []},
        {**SUITE, "tasks": ["A01", "A01"]},
        {**SUITE, "repeats": True},
        {**SUITE, "repeats": 4},
        {**SUITE, "title": "  "},
        {**SUITE, "out": "/user/path"},
        {**REPLAY, "adapter": "other"},
        {**REPLAY, "script": "{}"},
        {**REPLAY, "script": "x" * 65537},
        {**REPLAY, "case": "bad-case"},
        {**REPLAY, "live": True},
    ],
)
def test_disallow_out_of_contract_actions(tmp_path, request_payload):
    w = Workspace(tmp_path)
    with pytest.raises(ValueError):
        w.perform(request_payload)
    assert not w.records and not list(tmp_path.iterdir())


def test_replay_missing_state_and_restart(tmp_path):
    w = Workspace(tmp_path)
    lost = w.perform(REPLAY)["record"]
    assert lost["trials"][0]["handling"] == "pass"
    assert lost["trials"][0]["business"] == "fail"
    assert lost["trials"][0]["acknowledged"] is True
    limited = w.perform(
        {**REPLAY, "adapter": "jsonrpc", "case": "approved", "no_state": True, "route": "search"}
    )["record"]
    assert limited["trials"][0]["business"] == "unknown"
    assert limited["trials"][0]["persisted"] is None
    assert Workspace(tmp_path).state() == w.state()
    path = w.paths[limited["id"]]
    (path / "scores.jsonl").write_text("{}")
    with pytest.raises(ValueError):
        w.perform({"kind": "verify", "parent": limited["id"]})
    restored = Workspace(tmp_path)
    assert restored.warnings == 1 and list(restored.records) == [lost["id"]]


def test_regrade_pin_retained_across_restart_and_stale_revision_rejected(tmp_path):
    w = Workspace(tmp_path)
    record = w.perform(dict(kind="matrix", title="对照"))["record"]
    key = record["id"]
    original = {p.name: p.read_bytes() for p in w.paths[key].iterdir()}
    request = dict(kind="regrade", parent=key, rubric=RUBRIC)
    r = w.perform(request)["record"]["revisions"][0]
    assert r["changes"] == 8
    assert sum(n is None for n in r["scores"].values()) == 4
    assert {p.name: p.read_bytes() for p in w.paths[key].iterdir()} == original
    assert w.state() == Workspace(tmp_path).state()
    with pytest.raises(ValueError):
        w.perform(request)
    with pytest.raises(ValueError):
        w.perform(dict(request, rubric={**RUBRIC, "weights": {"other": 100}, "revision": "new"}))
    edits = next(tmp_path.glob("*/data/changes.jsonl"))
    edits.write_text("bad")
    with pytest.raises(ValueError):
        w.verified_snapshot()
    restored = Workspace(tmp_path)
    assert restored.records[key]["revisions"] == [] and restored.warnings == 1


def test_cli_exports_are_static_and_never_written_to_inputs(tmp_path, native, matrix):
    output = tmp_path / "snapshot.html"
    runner = CliRunner()
    args = [
        "studio",
        "--workspace",
        str(tmp_path / "work"),
        "--source",
        str(native),
        "--source",
        str(matrix),
        "--export",
    ]
    r = runner.invoke(app, [*args, str(output)])
    assert r.exit_code == 0, r.output
    raw = output.read_bytes()
    data = payload(raw)
    assert len(data["records"]) == 2 and data["token"] is None
    assert not (tmp_path / "work").exists()
    for target in [output, matrix / "client.html", native / "client.html", tmp_path / "bad.csv"]:
        assert runner.invoke(app, [*args, str(target)]).exit_code == 2
    assert output.read_bytes() == raw


def test_reject_modified_native_and_linked_sources(tmp_path, native):
    source = tmp_path / "copy"
    shutil.copytree(native, source)
    link = tmp_path / "linked"
    link.symlink_to(source, target_is_directory=True)
    with pytest.raises(ValueError):
        Workspace(tmp_path / "work", [link])
    with pytest.raises(ValueError):
        Workspace(source / "work", [source])
    (source / "trials/t00001/grade.json").write_text("{}")
    with pytest.raises(ValueError):
        Workspace(tmp_path / "work", [source])


@contextmanager
def serve(w):
    with Server(w, 0) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def exchange(server, path="/", obj=None, headers=None):
    client = HTTPConnection("127.0.0.1", server.server_port, timeout=12)
    try:
        hdrs = {
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{server.server_port}",
            "X-AtlasEval": server.token,
            **(headers or {}),
        }
        request = (
            None if obj is None else obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        )
        client.request("GET" if obj is None else "POST", path, body=request, headers=hdrs)
        response = client.getresponse()
        return response.status, response.read(), response.headers
    finally:
        client.close()


def test_http_client_runs_actions_and_exports_without_session(tmp_path):
    with serve(Workspace(tmp_path)) as s:
        assert s.server_address[0] == "127.0.0.1"
        code, raw, h = exchange(s)
        assert code == 200 and h["Cache-Control"] == "no-store"
        assert payload(raw)["token"] == s.token and b"connect-src 'self'" in raw
        code, res, _ = exchange(s, "/api/action", REPLAY)
        assert code == 200
        rec = json.loads(res)["record"]
        status, data, _ = exchange(s, "/api/action", dict(kind="verify", parent=rec["id"]))
        assert status == 200 and json.loads(data)["digest"] == rec["digest"]
        code, snapshot, h = exchange(s, "/snapshot.html")
        assert code == 200 and "attachment" in h["Content-Disposition"]
        assert s.token.encode() not in snapshot
        assert payload(snapshot)["records"] == [rec]
        assert exchange(s, "/runs/foo/report.html")[0] == 404
        assert exchange(s, "/other", REPLAY)[0] == 404


def test_http_rejects_invalid_payloads_before_launch(tmp_path):
    with serve(Workspace(tmp_path)) as s:
        for headers, code in [
            ({"Origin": "null"}, 403),
            ({"X-AtlasEval": "other"}, 403),
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Length": str(MAX_BODY + 1)}, 413),
        ]:
            assert exchange(s, "/api/action", REPLAY, headers)[0] == code
        assert exchange(s, headers={"Host": "not-the-app.invalid"})[0] == 403
        assert exchange(s, "/api/action", b'{"kind":1,"kind":2}')[0] == 400
        for request in ({"kind": []}, dict(REPLAY, script="unexpected content")):
            status, raw, _ = exchange(s, "/api/action", request)
            assert status == 422 and b"unexpected content" not in raw
        with s.gate:
            assert exchange(s, "/api/action", REPLAY)[0] == 409
            assert exchange(s, "/snapshot.html")[0] == 409
        assert exchange(s, "/snapshot.html", headers={"X-AtlasEval": "other"})[0] == 403
        assert exchange(s, "/snapshot.html")[0] == 422
    assert not list(tmp_path.iterdir())


def test_snapshot_rechecks_original_sources_and_labels(tmp_path):
    workspace = Workspace(tmp_path / "local")
    rec = workspace.perform(REPLAY)["record"]
    key = rec["id"]
    root = workspace.paths[key]
    mounted = Workspace(tmp_path / "other", iter([root]))
    assert mounted.verified_snapshot().state() == mounted.state()
    meta = root.parent / "meta.json"
    original = meta.read_bytes()
    meta.write_bytes(original.replace(REPLAY["title"].encode(), b"other"))
    assert meta.read_bytes() != original
    with pytest.raises(ValueError):
        workspace.verified_snapshot()
    meta.write_bytes(original)
    with serve(mounted) as s:
        assert exchange(s, "/snapshot.html")[0] == 200
        (root / "scores.jsonl").write_text("{}")
        status, body, h = exchange(s, "/snapshot.html")
        assert status == 422 and "Content-Disposition" not in h
        assert "核验" in json.loads(body)["error"]
        assert str(tmp_path).encode() not in body


def test_preview_needs_explicit_cloud_host(monkeypatch, tmp_path):
    monkeypatch.delenv("CODEX_PREVIEW_HOST", raising=False)
    result = CliRunner().invoke(app, ["studio", "--cloud-preview", "--workspace", str(tmp_path)])
    assert result.exit_code == 2
    assert not list(tmp_path.iterdir())


def test_library_is_explicit_selected_and_bound_to_verified_source(tmp_path, native):
    library = tmp_path / "runs"
    library.mkdir()
    source = library / "eligible"
    shutil.copytree(native, source)
    (library / "empty").mkdir()
    (library / "linked").symlink_to(native, target_is_directory=True)
    shutil.copytree(native, library / "empty/nested")
    home = tmp_path / "workspace"
    assert not Workspace(home).perform({"kind": "catalog"})["candidates"]
    ws = Workspace(home, library=library)
    assert not ws.records
    assert payload(page(ws, "session"))["library"] is True
    assert payload(page(ws))["library"] is False
    (choice,) = ws.perform(dict(kind="catalog"))["candidates"]
    assert not choice["loaded"] and choice["title"] == "eligible"
    assert str(library) not in str(choice)
    with pytest.raises(ValueError):
        ws.perform({"kind": "mount", "key": "../eligible"})
    row = ws.perform({"kind": "mount", "key": choice["key"]})["record"]
    assert row["id"] in ws.records
    assert ws.perform(dict(kind="catalog"))["candidates"][0]["loaded"]
    assert Workspace(home, library=library).state() == ws.state()
    assert not Workspace(home).records
    (source / "seal.json").write_text("{}")
    bad = Workspace(home, library=library)
    assert not bad.records and bad.warnings == 1
    with pytest.raises((ValueError, KeyError)):
        bad.perform({"kind": "mount", "key": choice["key"]})
