#!/usr/bin/env bash
# Fail when the committed src/schema.ts differs from what the backend yields now.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
OUT="$tmp/schema.ts" bash "$here/scripts/generate.sh"
if ! diff -u "$here/src/schema.ts" "$tmp/schema.ts"; then
  echo "::error::packages/shared-service-client/src/schema.ts is stale. Run: npm run generate -w @foundryx/shared-service-client, then commit it." >&2
  exit 1
fi
echo "client types match app.openapi()"
