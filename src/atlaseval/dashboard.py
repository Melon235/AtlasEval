"""Static, portable run explorer. No network requests or remote scripts."""

import json
from pathlib import Path

from .experiments import history
from .storage import read_json


def build(root: Path) -> Path:
    records = []
    for row in history(root):
        if not row["summary"] or row["shard"] != [1, 1]:
            continue
        base = root / row["id"]
        manifest = read_json(base / "manifest.json")
        row["engine"] = manifest.get("engine_digest", "")[:10]
        row["source"] = (manifest["experiment"].get("gateway") or {}).get("provider", "local")
        row["trials"] = []
        for slot in manifest["slots"]:
            folder = base / "trials" / slot["id"]
            grade = read_json(folder / "grade.json") if (folder / "grade.json").exists() else {}
            tags = (
                read_json(folder / "analysis.json")["categories"]
                if (folder / "analysis.json").exists()
                else []
            )
            row["trials"].append(
                {
                    **slot,
                    "state": grade.get("verdict", "unknown"),
                    "reason": grade.get("reason", "missing"),
                    "labels": tags,
                    "duration": grade.get("receipt", {}).get("duration_ms"),
                    "suite": manifest["tasks"][slot["task"]].get("category", "coding"),
                    "available": bool(grade),
                }
            )
        records.append(row)
    if not records:
        raise ValueError("no scored experiments")
    records.sort(key=lambda r: r["date"], reverse=True)
    raw = json.dumps(records, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    target = root / "index.html"
    target.write_text(
        Path(__file__).with_name("dashboard.html").read_text().replace("__PAYLOAD__", raw),
        encoding="utf8",
    )
    return target
