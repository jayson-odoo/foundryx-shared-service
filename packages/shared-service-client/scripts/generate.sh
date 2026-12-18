#!/usr/bin/env bash
# Regenerate src/schema.d.ts from the backend's app.openapi().
# PYTHON overrides the interpreter (CI and local venvs).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
repo="$(cd "$here/../.." && pwd)"
py="${PYTHON:-python3}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
(cd "$repo/service_backend" && PYTHONPATH="$repo/service_backend" "$py" "$here/scripts/dump_openapi.py" > "$tmp/openapi.json")
cd "$here"
npx --no-install openapi-typescript "$tmp/openapi.json" -o "${OUT:-src/schema.d.ts}"
