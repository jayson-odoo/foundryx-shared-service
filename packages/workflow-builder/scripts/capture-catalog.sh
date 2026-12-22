#!/usr/bin/env bash
# Regenerate test/fixtures/catalog.json from the backend's own route.
# PYTHON overrides the interpreter (a venv with service_backend/requirements.txt).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
repo="$(cd "$here/../.." && pwd)"
py="${PYTHON:-python3}"
copy="$repo/service_backend/tests/test_zz_capture_workflow_catalog.py"
trap 'rm -f "$copy"' EXIT
cp "$here/scripts/capture_catalog.py" "$copy"
mkdir -p "$here/test/fixtures"
cd "$repo/service_backend"
CATALOG_OUT="$here/test/fixtures/catalog.json" "$py" -m pytest -q -p no:cacheprovider "$copy"
