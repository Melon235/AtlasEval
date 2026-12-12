#!/usr/bin/env bash
# Linux, glibc, Node 22+ and npm. The build context contains no repository files.
set -euo pipefail
context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT
cp "$(command -v node)" "$context/node"
cp "$(dirname "$0")/clients.Dockerfile" "$context/Dockerfile"
npm install --prefix "$context/clients" --ignore-scripts --no-audit --no-fund \
    @qwen-code/qwen-code@0.29.9 @moonshot-ai/kimi-code@2.10.0
docker build --network=none --tag atlaseval-clients:0.2 "$context"
