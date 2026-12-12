import json
from pathlib import Path

data = json.loads(Path("output/report.json").read_text())
checks = {
    "schema": set(data) == {"counts", "failed"} and all(type(n) is int for n in data["counts"].values()),
    "counts": data["counts"] == {"ok": 2, "failed": 2, "running": 1},
    "failed": data["failed"] == ["audit", "index"],
}
