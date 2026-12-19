#!/usr/bin/env bash
# Reproduce P1 with synthetic inputs only. No model, external agent, server or container.
set -euo pipefail
umask 077
unset DEEPSEEK_API_KEY DEEPSEEK_BASE_URL OPENAI_API_KEY
export UV_OFFLINE=1
repo=$(cd "$(dirname "$0")/.." && pwd -P)
a="$repo/.venv/bin/atlaseval"
p="$repo/.venv/bin/python"
rubric="$repo/configs/office-evidence-first.json"
if [[ ! -x "$a" || ! -x "$p" ]]; then
    echo "Run uv sync --locked in the repository first." >&2
    exit 2
fi
if (( $# == 0 )); then
    output=$(mktemp -d)
elif (( $# == 1 )); then
    output=$1
    mkdir -m 700 -- "$output"
else
    echo "Usage: bash scripts/office_demo.sh [NEW_DIRECTORY]" >&2
    exit 2
fi

digest() {
    "$p" -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())' < "$1/summary.json"
}
verify_session() {
    "$a" office verify "$1" --summary-sha256 "$(digest "$1")" > /dev/null
}

base="$output/base"
"$a" office run --out "$base"
pin=$(digest "$base")
"$a" office verify "$base" --summary-sha256 "$pin" > /dev/null
for adapter in jsonrpc chat; do
    "$a" office play --case approved --adapter "$adapter" --script "$base/example-$adapter.jsonl" \
        --original fail --out "$output/$adapter" --require-success > /dev/null
    verify_session "$output/$adapter"
    "$p" "$repo/scripts/office_client.py" --case lost_write --adapter "$adapter" --route search \
        --out "$output/interactive-$adapter" > /dev/null
    verify_session "$output/interactive-$adapter"
done
# A missing independent snapshot is valid evidence of a limitation. It cannot pass the gate.
if "$a" office play --case approved --adapter chat --script "$base/example-chat.jsonl" \
    --no-state --require-success --out "$output/no-state" > /dev/null; then
    echo "Unexpected success without a state snapshot" >&2
    exit 1
else
    test "$?" -eq 1
fi
verify_session "$output/no-state"

rescore=(office regrade "$base" --source-sha256 "$pin" --rubric "$rubric")
"$a" "${rescore[@]}" --out "$output/alternate"
"$a" "${rescore[@]}" --verify "$output/alternate" \
    --summary-sha256 "$(digest "$output/alternate")" > /dev/null
"$p" - "$output" <<'PY'
import json
import sys
from pathlib import Path

output = Path(sys.argv[1])
def summary(folder):
    return json.loads((output / folder / "summary.json").read_bytes())

base = summary("base")
assert base["matching"] == base["trials"] == 40
assert base["equal_pairs"] == base["adapter_pairs"] == 20
assert base["workspace_matched"] == base["workspace_total"] == 3
assert base["primary"]["business"] == {"pass": 12, "fail": 12}
assert base["primary"]["handling"] == {"pass": 24}
assert base["checks_passed"] and not base["real_agent_verified"]
sessions = []
for adapter in ("chat", "jsonrpc"):
    row = json.loads((output / adapter / "scores.jsonl").read_bytes())
    assert row["original"] == "fail" and row["end_to_end"] == "pass"
    dynamic = json.loads((output / f"interactive-{adapter}" / "scores.jsonl").read_bytes())
    assert dynamic["handling"] == "pass" and dynamic["business"] == "fail"
    assert dynamic["acknowledged"] and dynamic["write_count"] == 0
    sessions.append(dynamic)
assert sessions[0] == sessions[1]
assert summary("no-state")["primary"]["end_to_end"] == {"unknown": 1}
alternate = summary("alternate")
assert alternate["changed"] == 8 and alternate["unknown"] == 4
assert alternate["hard_changes"] == 0
print("已离线重建全部验收材料。")
print(output / "base" / "report.html")
print(output / "alternate" / "report.html")
PY
