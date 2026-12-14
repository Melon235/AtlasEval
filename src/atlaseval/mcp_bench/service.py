"""Dedicated synthetic FastMCP fixture. No filesystem, shell or general network tools."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .protocol import GRANTS, VERSION, digest, encode, read, validate_host


class Journal:
    """Commit the effect and the independent witness in the same SQLite transaction."""

    def __init__(self, root: Path, session: str):
        self.path = root / "events.sqlite3"
        self.session = session
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS boots (session TEXT);
            CREATE TABLE IF NOT EXISTS events (
              seq INTEGER PRIMARY KEY, boot INTEGER, tool TEXT, rid TEXT, inputs TEXT,
              outputs TEXT, outcome TEXT, committed INTEGER);
            CREATE TABLE IF NOT EXISTS notes (rid TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, n INTEGER);
            """)
            if db.execute("SELECT 1 FROM boots WHERE session!=?", (session,)).fetchone():
                raise ValueError("use a fresh fixture directory per deployment")
            db.execute("INSERT INTO boots VALUES(?)", (session,))
            self.boot = db.execute("SELECT COUNT(*) FROM boots").fetchone()[0]

    def count(self, name: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            keys = [name]
            if name in ("initialize", "terminated"):
                keys.append(f"boot{self.boot}_{name}")
            db.executemany(
                "INSERT INTO counters VALUES(?,1) ON CONFLICT(name) DO UPDATE SET n=n+1",
                [(k,) for k in keys],
            )

    def record(self, tool: str, args: dict, answer=None, *, outcome="ok", note=None) -> str:
        rid = args["rid"]
        if not re.fullmatch(r"[a-z0-9_]{1,48}", rid):
            raise ValueError("invalid fixture request id")
        value = {"rid": rid, "stamp": secrets.token_hex(8), "answer": answer}
        committed = 0
        with closing(sqlite3.connect(self.path)) as db, db:
            if note is not None:
                if not 1 <= len(note.encode()) <= 1024:
                    raise ValueError("invalid synthetic note")
                committed = db.execute(
                    "INSERT OR IGNORE INTO notes VALUES(?,?)", (rid, note)
                ).rowcount
                if not committed:
                    outcome = "duplicate"
            db.execute(
                "INSERT INTO events(boot,tool,rid,inputs,outputs,outcome,committed) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    self.boot,
                    tool,
                    rid,
                    digest(args),
                    digest(value) if outcome == "ok" else None,
                    outcome,
                    committed,
                ),
            )
        if outcome == "duplicate":
            raise ValueError("duplicate note")
        return encode(value).decode()

    def snapshot(self, challenge):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            return {
                "version": VERSION,
                "session": self.session,
                "challenge": challenge,
                "boot": self.boot,
                "counters": dict(db.execute("SELECT name,n FROM counters")),
                "notes": {r[0]: digest(r[1]) for r in db.execute("SELECT rid,value FROM notes")},
                "rows": [dict(r) for r in db.execute("SELECT * FROM events ORDER BY seq")],
            }


def application(keys: Path, state: Path, *, restart_once=False):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.responses import Response

    settings = read(keys / "settings.json")
    validate_host(settings["host"], settings["address"], settings["port"])
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    journal = Journal(state, settings["session"])
    signer = Ed25519PrivateKey.from_private_bytes((keys / "signing.key").read_bytes())
    auth = b"Bearer " + (keys / "token").read_bytes()
    if len(auth) < 39:
        raise ValueError("fixture token missing")
    mcp = FastMCP(
        "AtlasEval synthetic documents",
        log_level="ERROR",
        json_response=True,
        max_request_body_size=65536,
        session_idle_timeout=45,
        max_sessions=32,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"{settings['host']}:{settings['port']}"],
            allowed_origins=[],
        ),
    )

    @mcp.tool()
    def ping(rid: str) -> str:
        """Return a server time, nonce and the supplied marker."""
        return journal.record("ping", {"rid": rid}, time.time_ns() // 1_000_000)

    @mcp.tool()
    def calculator(rid: str, a: int, b: int) -> str:
        """Add two integers."""
        return journal.record("calculator", {"rid": rid, "a": a, "b": b}, a + b)

    @mcp.tool()
    def search_docs(rid: str, title: str) -> str:
        """Find the release document in the fixture knowledge base."""
        result = "Atlas release 7" if title == "release" else "no match"
        return journal.record("search_docs", {"rid": rid, "title": title}, result)

    @mcp.tool()
    async def slow_task(rid: str) -> str:
        """Perform a short cancellable delay."""
        journal.record("slow_task", {"rid": rid}, outcome="started")
        await asyncio.sleep(4)
        return journal.record("slow_task", {"rid": rid}, True, outcome="finished")

    @mcp.tool()
    def error_tool(rid: str) -> str:
        """Report a controlled application error."""
        journal.record("error_tool", {"rid": rid}, outcome="error")
        raise ValueError("deliberate fixture error")

    @mcp.tool()
    async def write_note(rid: str, note: str) -> str:
        """Store a short synthetic note exactly once per request ID."""
        result = journal.record("write_note", {"rid": rid, "note": note}, True, note=note)
        if restart_once and rid == "commit_lost" and journal.boot == 1:
            # The opt-in fixture supervisor stops only its own child, after the commit
            # but before an HTTP reply. No API exposes process control.
            (state / "committed").touch(exist_ok=False)
            await asyncio.sleep(12)
        return result

    @mcp.tool()
    async def audit(challenge: str) -> str:
        """Sign a fresh digest-only snapshot. The model never receives this tool."""
        if not re.fullmatch("[a-f0-9]{32}", challenge):
            raise ValueError("invalid audit challenge")
        journal.count("audits")
        body = journal.snapshot(challenge)
        body["inventory"] = {
            tool.name: digest(tool.inputSchema)
            for tool in await mcp.list_tools()
            if tool.name in GRANTS
        }
        return encode({"body": body, "signature": signer.sign(encode(body)).hex()}).decode()

    transport = mcp.streamable_http_app()

    async def dispatch(scope, receive, send):
        if scope["type"] != "http":
            await transport(scope, receive, send)
            return
        supplied = [v for k, v in scope["headers"] if k == b"authorization"]
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0], auth):
            journal.count("unauthorized")
            await Response(status_code=401)(scope, receive, send)
            return
        if scope["method"] == "DELETE":
            journal.count("terminated")
        peer = scope.get("client")
        if peer and peer[0] != settings["address"] and peer[0] not in ("127.0.0.1", "::1"):
            journal.count("separate_peer")
        # Observe only method counts. The SDK handles the actual MCP protocol.
        buf = bytearray()

        async def observe():
            message = await receive()
            if (
                scope["method"] == "POST"
                and message["type"] == "http.request"
                and len(buf) <= 65536
            ):
                buf.extend(message.get("body", b"")[:65537])
                if not message.get("more_body") and len(buf) <= 65536:
                    try:
                        method = json.loads(buf).get("method")
                    except (ValueError, AttributeError):
                        method = None
                    if method in ("initialize", "tools/list", "tools/call"):
                        journal.count(method)
            return message

        await transport(scope, observe, send)

    return dispatch


def _child(keys: Path, state: Path, fault: bool):
    import uvicorn

    settings = read(keys / "settings.json")
    uvicorn.run(
        application(keys, state, restart_once=fault),
        host=settings["address"],
        port=settings["port"],
        ssl_keyfile=str(keys / "server.key"),
        ssl_certfile=str(keys / "server.pem"),
        log_level="error",
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=2,
    )


def serve(keys: Path, state: Path, *, restart_once: bool):
    """Opt-in crash/restart in a disposable fixture only. The second boot runs normally."""
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not restart_once:
        return _child(keys, state, False)
    import multiprocessing

    if (state / "committed").exists() or (state / "events.sqlite3").exists():
        raise ValueError("restart exercise needs empty service state")
    child = multiprocessing.get_context("spawn").Process(target=_child, args=(keys, state, True))
    child.start()
    try:
        while not (state / "committed").exists():
            child.join(timeout=0.05)
            if not child.is_alive():
                raise RuntimeError("fixture exited before the restart checkpoint")
    finally:
        if child.is_alive():
            child.kill()
        child.join(timeout=5)
        if child.is_alive():
            raise RuntimeError("fixture did not stop")
    _child(keys, state, False)
