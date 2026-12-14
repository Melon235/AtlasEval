"""Build an offline site tree from the matching locked Linux runtime installation.

Use the Python 3.12 environment provisioned for AtlasRuntime. No .pth entry,
local project, configuration, secret or console script belongs in this tree.
"""

import base64
import hashlib
import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path

from packaging.requirements import Requirement


def stage(lock: Path, target: Path) -> None:
    if sys.version_info[:2] != (3, 12) or not sys.platform.startswith("linux"):
        raise ValueError("use the locked Linux Python 3.12 environment")
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise ValueError("need an empty site directory")
    count = files = 0
    for line in lock.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        if req.marker and not req.marker.evaluate():
            continue
        dist = distribution(req.name)
        if dist.version not in req.specifier or not dist.files:
            raise ValueError(f"missing locked distribution {req.name}")
        count += 1
        for path in dist.files:
            if path.is_absolute() or ".." in path.parts or path.suffix in (".pyc", ".pth"):
                continue
            if path.name in ("direct_url.json", "uv_cache.json", "uv_build.json"):
                continue
            src = Path(dist.locate_file(path))
            if not path.hash:
                if path.name == "RECORD":
                    continue
                raise ValueError(f"unverified input {path}")
            actual = hashlib.new(path.hash.mode, src.read_bytes()).digest()
            if base64.urlsafe_b64encode(actual).decode().rstrip("=") != path.hash.value:
                raise ValueError(f"installed file differs from RECORD for {path}")
            dst = target / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            files += 1
    print(f"Checked {count} locked distributions and {files} files")


if __name__ == "__main__":
    stage(Path(sys.argv[1]), Path(sys.argv[2]))
