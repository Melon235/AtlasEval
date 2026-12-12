#!/usr/bin/env bash
set -euo pipefail
uv sync --locked --extra tokenizer
uv run --frozen ruff check .
uv run --frozen ruff format --check src tests
uv run --frozen --extra tokenizer pytest -q
uv run --frozen atlaseval plan configs/pilot.yaml > /dev/null
uv run --frozen atlaseval run configs/portable.yaml --allow-command --fail-on-failure
uv run --frozen atlaseval dashboard
uv build --offline
