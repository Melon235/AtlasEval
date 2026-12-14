"""Verify all trial seals before reporting pooled call latencies for a single build."""

from __future__ import annotations

from pathlib import Path

from .protocol import VERSION, digest, read
from .report import verify
from .score import _latency


def aggregate(root: Path, *, expected=None):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("MCP batch directory required")
    build = read(root / "build.json", 16384)
    count = build["trials"]
    if type(count) is not int or not 1 <= count <= 10:
        raise ValueError("MCP invalid trial count")
    build_id = digest(build)
    names = [f"run-{i:02d}" for i in range(1, count + 1)]
    if {p.name for p in root.glob("run-*")} != set(names):
        raise ValueError("MCP trial coverage mismatch")
    results = []
    timings = []
    sessions = set()
    keys = set()
    for name in names:
        path = root / name
        if path.is_symlink() or not path.is_dir():
            raise ValueError("MCP missing run directory")
        identity = read(path / "identity.json", 4096)
        stored = read(path / "result.json", 65536)
        key = identity["public_key"]
        session = identity["session"]
        if session in sessions or key in keys:
            raise ValueError("MCP session or signing key reused")
        verified = verify(path / "acceptance", key=key, expected=stored["seal_sha256"])
        if (
            digest(stored) != digest(verified)
            or verified.get("build_sha256") != build_id
            or identity["version"] != VERSION
            or verified["session"] != session
            or verified["mode"] != build["mode"]
        ):
            raise ValueError("MCP trial belongs to another build, mode or session")
        client = read(path / "acceptance/client.json")
        if client["samples"] != build["samples"] or client["concurrency"] != build["concurrency"]:
            raise ValueError("MCP mixed load configurations")
        sessions.add(session)
        keys.add(key)
        timings.extend(r["ms"] for r in client["calls"] if r["rid"].startswith("load_"))
        results.append(verified)

    def total(metric):
        return sum(r["metrics"][metric] for r in results)

    result = {
        "version": VERSION,
        "build_sha256": build_id,
        "mode": build["mode"],
        "passed": all(r["passed"] for r in results),
        "live_verified": all(r["live_verified"] for r in results),
        "trials": count,
        "concurrency": build["concurrency"],
        "load_calls": total("load_calls"),
        "correct": total("correct"),
        "success": total("correct") / total("load_calls"),
        "timed_calls": len(timings),
        "latency": _latency(timings),
        "checks_passed": sum(r["checks_passed"] for r in results),
        "checks_total": sum(r["checks_total"] for r in results),
        "business_calls": total("business_calls"),
        "committed": total("committed"),
        "duplicate_writes": total("duplicate_writes"),
        "unknown_actions": total("unknown_actions"),
        "model_cost_cny": round(
            sum(r["metrics"]["provider"].get("cost_cny", 0) for r in results), 10
        ),
        "runs": [
            {
                "name": name,
                "session": r["session"],
                "seal_sha256": r["seal_sha256"],
                "passed": r["passed"],
                "latency": r["metrics"]["latency"],
            }
            for name, r in zip(names, results, strict=True)
        ],
    }
    result["aggregate_sha256"] = digest(result)
    previous = root / "aggregate.json"
    if (expected is not None and result["aggregate_sha256"] != expected) or (
        (previous.exists() or previous.is_symlink()) and digest(read(previous)) != digest(result)
    ):
        raise ValueError("MCP aggregate digest mismatch")
    return result
