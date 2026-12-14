"""A single-budget, trial-local meter accessible only from the client bind mount."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from ..budget import reserve
from ..gateway import serve
from .live import drive, new_meter, provider_receipt, require_ready
from .provision import private_file
from .simulation import LocalMeter


@contextmanager
def host_meter(keys, *, session, live, enabled):
    """Run on the Host, never in the MCP fixture or the Agent."""
    if not enabled:
        if live:
            raise ValueError("paid runs require a Host meter")
        yield None
        return
    if live:
        require_ready()
        meter = new_meter()
    else:
        meter = LocalMeter()
    socket = keys / "meter.sock"
    token = keys / "meter.token"
    if socket.exists() or socket.is_symlink():
        raise ValueError("new private meter directory required")
    # A random, one-run capability for the local meter. No provider key is mounted.
    private_file(token, meter.key.encode())
    try:
        with (
            reserve(meter.ledger, "mcp-" + session),
            serve(meter, unix_socket=socket, final_receipt=lambda m: provider_receipt(m, {})),
        ):
            yield meter
    finally:
        token.unlink(missing_ok=True)
        if socket.is_socket():
            socket.unlink()


async def run_with_host(lab, root):
    import httpx

    path = lab.keys / "meter.sock"
    if not path.is_socket() or path.is_symlink():
        raise ValueError("MCP Host meter unavailable")
    endpoint = SimpleNamespace(
        key=(lab.keys / "meter.token").read_text(), url="http://localhost/v1"
    )

    def transport():
        return httpx.AsyncHTTPTransport(uds=str(path), trust_env=False, retries=0)

    value, note, roles = await drive(lab, root, endpoint, transport=transport())
    async with httpx.AsyncClient(transport=transport(), trust_env=False, timeout=10) as client:
        result = await client.post(
            "http://localhost/finish", headers={"Authorization": "Bearer " + endpoint.key}, json={}
        )
        result.raise_for_status()
        receipt = result.json()
    if receipt["source"] not in ("offline", "openai"):
        raise ValueError("MCP meter type mismatch")
    value["mode"] = "simulated" if receipt["source"] == "offline" else "deepseek"
    value["provider"] = {**receipt, "roles": roles}
    return value, note if receipt["settled"] else None
