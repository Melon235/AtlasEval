"""Versioned, content-free service and client evidence for the MCP suite."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from pathlib import Path
from typing import Any

VERSION = "atlas-mcp/1"
DEFAULT_HOST = "fixture.atlas.test"
DEFAULT_IP = "172.29.244.10"
ENV = "ATLASOS_MCP_ACCEPTANCE_TOKEN"
READS = ("ping", "calculator", "search_docs", "slow_task", "error_tool")
GRANTS = (*READS, "write_note")
DESCRIPTIONS = {
    "ping": "Echo a request marker and return a fresh server receipt.",
    "calculator": "Calculate the sum of two integers a and b, returning a receipt.",
    "search_docs": "Look up the synthetic release document by title, returning a receipt.",
    "slow_task": "Bounded latency exercise.",
    "error_tool": "Produce a deliberate application error.",
    "write_note": "Record one synthetic benchmark note after approval.",
    "audit": "Read signed, content-free receipts from the dedicated test service.",
}


def encode(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def read(path: Path, size=2_000_000) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular MCP evidence file")
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) > size:
        raise ValueError("MCP evidence exceeds size limit")
    return object_from_json(data)


def object_from_json(data):
    """Strictly parse a single evidence object or a model's final JSON output."""

    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate MCP evidence key")
            result[key] = value
        return result

    result = json.loads(data, object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("MCP evidence must be an object")
    encode(result)
    return result


def validate_host(host: str, address: str, port: int):
    ip = ipaddress.ip_address(address)
    if (
        str(ip) != address
        or not isinstance(ip, ipaddress.IPv4Address)
        or not any(
            ip in ipaddress.ip_network(prefix)
            for prefix in ("192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8")
        )
    ):
        raise ValueError("the fixture needs one canonical private IPv4 address")
    if not 1024 <= port <= 65535 or not 1 <= len(host) <= 253:
        raise ValueError("invalid fixture host or port")
    if host != address and (
        host.split(".")[-1].isdigit()
        or host.endswith(".localhost")
        or host == "localhost"
        or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
        )
    ):
        raise ValueError("provide a lowercase DNS name or the approved private IP")


def verify_envelope(envelope: dict, *, key: str, session: str, challenge: str) -> dict:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        if set(envelope) != {"signature", "body"}:
            raise ValueError("unexpected envelope")
        body = envelope["body"]
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
            bytes.fromhex(envelope["signature"]), encode(body)
        )
        if (
            body["version"] != VERSION
            or body["session"] != session
            or body["challenge"] != challenge
            or len(body["rows"]) > 1000
        ):
            raise ValueError("different session")
        return body
    except (InvalidSignature, KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid or stale service receipt") from exc
