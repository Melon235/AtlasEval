"""Check Atlas delivery paths with synthetic content under the Atlas interpreter."""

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


if __name__ == "__main__":
    # The preflight sends only paths and returns counts, never a prompt or a file.
    result = {}
    for task, (files, targets) in json.load(sys.stdin).items():
        report = probe(set(files), set(targets))
        result[task] = {key: len(items) for key, items in report.items()}
    print(json.dumps(result))
