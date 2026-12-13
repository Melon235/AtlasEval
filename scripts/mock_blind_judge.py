"""Create a deliberately weak blind control from a local request. Never execute submissions."""

import argparse
from pathlib import Path

from atlaseval.external.core import _json
from atlaseval.external.protocol import document


def predict(item):
    files = item["files"]
    if not files:
        verdict, p = "abstain", None
    elif any("NotImplementedError" in text for text in files.values()):
        verdict, p = "fail", 0.1
    else:
        verdict, p = "pass", 0.8
    return {"id": item["id"], "verdict": verdict, "p_pass": p}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("response", type=Path)
    args = parser.parse_args()
    request, _ = document(args.request)
    result = dict(
        model="mock-file-check",
        evidence_sha256=request["evidence_sha256"],
        judgments=[predict(item) for item in request["items"]],
    )
    with args.response.open("xb") as output:
        output.write(_json(result))
