#!/bin/sh
set -eu
mkdir -p /logs/verifier
python - <<'PY'
from pathlib import Path
result = Path("/app/total.txt")
correct = result.is_file() and result.read_bytes() in (b"42", b"42\n")
Path("/logs/verifier/reward.txt").write_text(str(int(correct)))
PY
