#!/usr/bin/env bash
# Run only bundled fixture agents and a deliberately weak rule judge.
set -euo pipefail
cd "$(dirname "$0")/.."
unset DEEPSEEK_API_KEY DEEPSEEK_BASE_URL OPENAI_API_KEY
a=.venv/bin/atlaseval
p=.venv/bin/python
if (( $# == 0 )); then
    output=$(mktemp -d)
else
    output=$1
    mkdir -m 700 -- "$output"
fi
"$a" run configs/statistics.yaml --out "$output"
runs=("$output"/statistics-*)
test "${#runs[@]}" -eq 1
run=${runs[0]}
"$a" verify "$run" > /dev/null
"$a" judge "$run" --out "$output/blind"
"$p" scripts/mock_blind_judge.py "$output/blind/request.json" "$output/votes.json"
"$a" judge "$run" --response "$output/votes.json" --out "$output/judge"
"$a" calibration audit "$output/judge" --run "$run" --out "$output/audit"
"$a" calibration audit "$output/judge" --run "$run" --verify "$output/audit"
trial=$("$p" - "$output/audit/trials.jsonl" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    print(next(t["trial"] for t in map(json.loads,f) if t["conflict"] and t["out_of_scope_files"]))
PY
)
"$a" calibration propose "$run" --trial "$trial" --template protected_input --out "$output/proposal"
"$a" calibration regress --out "$output/regression"
"$a" calibration regress --verify "$output/regression"
"$a" calibration pilot --out "$output/pilot"
"$a" calibration pilot --verify "$output/pilot"
"$a" calibration dataset "$output/pilot/dataset.json" --out "$output/inventory"
"$a" calibration dataset "$output/regression/review-dataset.json" --out "$output/regression-inventory"
"$p" - "$output" <<'PY'
import json, sys
from pathlib import Path
out=Path(sys.argv[1])
def summary(name):
    return json.loads((out/name/"summary.json").read_bytes())
audit=summary("audit")
counts=summary("regression")
pilot=summary("pilot")
assert (audit["overall"]["total"],audit["overall"]["evaluated"],audit["problems"])==(90,81,9)
assert len(audit["conflicts"])==1 and audit["conflicts"][0]["counts"]=={"pass":3,"fail":3}
assert counts["matching"]==9 and counts["outcomes"]=={"pass":3,"fail":3,"unknown":3}
assert summary("regression-inventory")["problems"]==3
assert pilot["human_reviews"]==0 and pilot["origin"]=="simulation"
assert pilot["targets"]["process"]["status"]["disputed"]==1
assert summary("inventory")["cases"]==24 and summary("inventory")["eligible"]
print("Offline controls verified:", out.resolve())
PY
