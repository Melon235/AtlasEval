"""Probe Direct path compatibility, using only synthetic files and a trusted Atlas checkout.

Run under the pinned AtlasRuntime interpreter. Does not import submissions, send
model requests or start any workers. Paths that disappear are an integration
warning. This probe does not replace grading and does not rewrite a run.
"""

import argparse
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from atlasos.app.workspace import materialise, resolve_seed
from atlasos.sandbox.export import _EXPORT_HELPER


def probe(files, outputs):
    with TemporaryDirectory() as folder:
        base = Path(folder)
        source, work, archive = base / "seed", base / "tree", base / "files.tar"
        source.mkdir()
        for name in files | outputs:
            if (
                not name
                or name.startswith("/")
                or any(part in ("", ".", "..", ".git") for part in name.split("/"))
            ):
                raise ValueError("expected relative file names")
        for name in files:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("input")
        seed = resolve_seed("seed", roots=(base,), new_paths=tuple(sorted(outputs - files)))
        materialise(seed, work)
        present = {name for name in files if (work / name).is_file()}
        # A valid agent may update tracked files or add an authorized deliverable.
        for name in outputs:
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic edit")
        subprocess.run(
            [sys.executable, "-I", "-c", _EXPORT_HELPER, str(work), str(archive)],
            check=True,
            timeout=20,
            capture_output=True,
        )
        with tarfile.open(archive) as bundle:
            exported = set(bundle.getnames())
        return {
            "seed_loss": sorted(files - present),
            "export_loss": sorted((present | outputs) - exported),
            "missing_targets": sorted(outputs - exported),
        }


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
