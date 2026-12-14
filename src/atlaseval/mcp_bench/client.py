"""AtlasRuntime adapter for the signed, private test service. No arbitrary tool endpoints."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from .protocol import DESCRIPTIONS, ENV, GRANTS, VERSION, read, validate_host, verify_envelope


class Lab:
    def __init__(self, keys: Path):
        self.keys = keys.resolve(strict=True)
        self.cfg = read(keys / "settings.json", 4096)
        cfg = self.cfg
        validate_host(cfg["host"], cfg["address"], cfg["port"])
        if (
            cfg["version"] != VERSION
            or (keys / "signing.key").exists()
            or (keys / "server.key").exists()
        ):
            raise ValueError("use only the private client bundle")
        self.session = cfg["session"]
        self.key = cfg["public_key"]
        self.token = (keys / "token").read_text()
        if len(self.token) < 32:
            raise ValueError("incomplete fixture credentials")
        self.challenge = secrets.token_hex(16)
        self.peers = set()
        self.verified = False
        self.pins = {}
        self.links = {"attempted": 0, "connected": 0, "closed": 0}

    @contextmanager
    def credential(self, *, invalid=False):
        old = os.environ.get(ENV)
        try:
            os.environ[ENV] = secrets.token_urlsafe(32) if invalid else self.token
            yield
        finally:
            if old is None:
                os.environ.pop(ENV, None)
            else:
                os.environ[ENV] = old

    def profile(self, names=GRANTS, *, agents=("main",), **changes):
        from atlasos.remote_mcp import RemoteMCPServer

        cfg = self.cfg
        return RemoteMCPServer.model_validate(
            {
                "name": "lab",
                "url": f"https://{cfg['host']}:{cfg['port']}/mcp",
                "allowed_hosts": [cfg["host"]],
                "private_ips": [cfg["address"]],
                "auth_token_env": ENV,
                "ca_file": str(self.keys / "ca.pem"),
                "timeout": 8,
                "allowed_agents": agents,
                "tools": [
                    {
                        "name": name,
                        "decision": "REQUIRE_HUMAN" if name == "write_note" else "ALLOW",
                        "description": DESCRIPTIONS[name],
                        "schema_sha256": self.pins.get(name),
                        "side_effecting": name == "write_note",
                    }
                    for name in names
                ],
                **changes,
            }
        )

    @asynccontextmanager
    async def open(self, server=None, *, actor="main", events=None, count=True):
        from atlasos.tools.mcp_governance import MCPConnection

        connection = MCPConnection(
            server or self.profile(),
            run_id=self.session,
            agent_id=actor,
            permit=lambda: True,
            emit=(events if events is not None else []).append,
        )
        connected = False
        try:
            if count:
                self.links["attempted"] += 1
            await connection.connect()
            connected = True
            if count:
                self.links["connected"] += 1
            self.peers.add(connection.client.binding[0])
            yield connection
        finally:
            await connection.close()
            if count and connected and not connection.client.is_connected:
                self.links["closed"] += 1

    async def invoke(self, connection, name, args, *, actor="main"):
        from anycode.types import AgentInfo, ExecutionContext, ToolUseContext

        ctx = ToolUseContext(
            agent=AgentInfo(name=actor, role="main", model="deterministic"),
            execution_context=ExecutionContext(
                principal="user:fixture", attributes={"run_id": self.session, "worker_id": actor}
            ),
        )
        definition = next(d for d in connection.definitions if d.name == "mcp_lab_" + name)
        return await definition.execute(definition.input_model.model_validate(args), ctx)

    async def audit(self, challenge):
        async with self.open(self.profile(("audit",))) as conn:
            response = await self.invoke(conn, "audit", {"challenge": challenge})
            if response.is_error:
                raise ValueError("no signed service observation")
            record = json.loads(response.data)
            verify_envelope(record, key=self.key, session=self.session, challenge=challenge)
            self.verified = True
            return record

    async def ready(self, *, reboot=False):
        """Wait only on discovery. A business tool is never retried after an ambiguous outcome."""
        start = time.monotonic()
        while True:
            try:
                async with self.open(count=False) as conn:
                    inventory = {v["tool"]: v["schema_digest"] for v in conn.tools}
                if set(inventory) != set(GRANTS):
                    raise ValueError("unexpected tool inventory")
                return inventory
            except (OSError, ValueError) as exc:
                if time.monotonic() - start > 25:
                    raise ValueError(
                        "fixture reboot failed" if reboot else "fixture not ready"
                    ) from exc
                await asyncio.sleep(0.4)
