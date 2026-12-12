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
uv build --offline
