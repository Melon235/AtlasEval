#!/usr/bin/env bash
set -euo pipefail
uv sync --locked --extra tokenizer
uv run --frozen ruff check .
uv run --frozen ruff format --check src tests
uv run --frozen --extra tokenizer pytest -q
uv run --frozen atlaseval plan configs/pilot.yaml > /dev/null
smoke_root=$(mktemp -d)
uv run --frozen atlaseval run configs/portable.yaml --out "$smoke_root" --allow-command --fail-on-failure
uv run --frozen atlaseval diagnose "$smoke_root"/portable-*/
uv run --frozen atlaseval trace "$smoke_root"/portable-*/
uv run --frozen atlaseval knowledge "$smoke_root"/portable-*/ --anonymous
uv run --frozen atlaseval verify-knowledge "$smoke_root"/portable-*/ "$smoke_root"/portable-*/knowledge/*/
uv run --frozen atlaseval dashboard --root "$smoke_root"
uv run --frozen atlaseval judge "$smoke_root"/portable-*/ --out "$smoke_root/blind"
uv run --frozen python scripts/mock_blind_judge.py "$smoke_root/blind/request.json" "$smoke_root/votes.json"
uv run --frozen atlaseval judge "$smoke_root"/portable-*/ --response "$smoke_root/votes.json" --out "$smoke_root/judge"
uv run --frozen atlaseval judge "$smoke_root"/portable-*/ --verify "$smoke_root/judge"
bash scripts/calibration_demo.sh "$smoke_root/calibration-demo"
bash scripts/office_demo.sh "$smoke_root/office-demo"
uv run --frozen atlaseval studio --workspace "$smoke_root/studio" \
    --source "$smoke_root"/portable-*/ --source "$smoke_root/office-demo/base" \
    --export "$smoke_root/studio.html"
test -s "$smoke_root/studio.html"
uv run --frozen python scripts/calibration_session.py prepare --out "$smoke_root/blank-review"
uv run --frozen atlaseval calibration collect "$smoke_root/blank-review" \
    --verify "$smoke_root/blank-review/initial"
bench=configs/benchmarks
uv run --frozen atlaseval benchmark prepare tau2-bench "$bench/retail" --domain retail \
    --samples 3 --fixture --revision synthetic-1 --out "$smoke_root/pack"
inputs=("$smoke_root/pack" "$bench/retail" --result "alpha=$bench/results/alpha.json" \
    --result "beta=$bench/results/beta.json")
uv run --frozen atlaseval benchmark score "${inputs[@]}" --out "$smoke_root/report" --require-complete
uv run --frozen atlaseval benchmark verify "${inputs[@]}" --report "$smoke_root/report"
comparison=(--pack "${inputs[0]}" --source "${inputs[1]}" "${inputs[@]:2}" --labels "$bench/retail-labels.json")
uv run --frozen atlaseval reliability "${comparison[@]}" --out "$smoke_root/stats" --require-complete
uv run --frozen atlaseval reliability "${comparison[@]}" --verify "$smoke_root/stats"
uv run --frozen python scripts/prepare_benchmark_demo.py "$smoke_root/demo"
uv run --frozen atlaseval benchmark prepare swe-bench "$smoke_root/demo/swe.json" \
    --revision demo --fixture --out "$smoke_root/swe-pack"
external=("$smoke_root/swe-pack" "$smoke_root/demo/swe.json" configs/benchmark-demo.yaml)
uv run --frozen atlaseval benchmark run "${external[@]}" --allow-command \
    --repo-root "$smoke_root/demo/repos" --out "$smoke_root/delivery"
uv run --frozen atlaseval benchmark verify-run "${external[@]}" "$smoke_root/delivery"
uv build --offline
