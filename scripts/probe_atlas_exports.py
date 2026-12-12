"""Probe Direct path compatibility, using only synthetic files and a trusted Atlas checkout.

Run under the pinned AtlasRuntime interpreter. Does not import submissions, send
model requests or start any workers. Paths that disappear are an integration
warning. This probe does not replace grading and does not rewrite a run.
"""

import argparse
import json
import runpy
from pathlib import Path

# Also works with -I in the Atlas environment without installing AtlasEval.
bridge = Path(__file__).resolve().parents[1] / "src/atlaseval/adapters/atlas_exports.py"
probe = runpy.run_path(str(bridge))["probe"]


def main(run):
    manifest = json.loads((run / "manifest.json").read_text())
    results = {}
    for tid, task in manifest["tasks"].items():
        if not tid or not all(c.isalnum() or c in "-_" for c in tid):
            raise ValueError("invalid task id")
        root = run / "inputs" / tid
        if not root.is_dir() or root.is_symlink():
            raise ValueError("missing task inputs")
        names = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        results[tid] = probe(names, set(task["allowed"]))
    print(json.dumps(results, sort_keys=True, indent=2))
    return int(any(any(item.values()) for item in results.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    raise SystemExit(main(parser.parse_args().run))
