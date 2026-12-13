"""Host-only local handoff. Runs under Harbor or τ², with no AtlasEval dependencies."""

import json
import os
import time
from pathlib import Path


def mailbox() -> Path:
    return Path(os.environ["ATLASEVAL_HANDOFF"])


def turn(index: int, payload: dict):
    root = mailbox()
    tmp = root / f"{index}.tmp"
    tmp.write_text(json.dumps(payload))
    tmp.replace(root / f"{index}.request")
    result = root / f"{index}.response"
    while not result.is_file():
        time.sleep(0.03)
    reply = json.loads(result.read_bytes())
    if not reply["ok"]:
        raise RuntimeError("AtlasEval agent turn failed")
    return reply["value"]
