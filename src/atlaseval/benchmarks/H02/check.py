import json
from pathlib import Path

doc = json.loads(Path("output/totals.json").read_text())
data = doc if isinstance(doc, dict) else {}
gross = data.get("gross")
checks = {
    "schema": set(data) == {"gross", "ids"} and isinstance(gross, dict)
              and all(type(x) is int for x in gross.values()),
    "ids": data.get("ids") == ["r1", "r3", "r4"],
    "gross": gross == {"east": 730, "west": 195},
}
