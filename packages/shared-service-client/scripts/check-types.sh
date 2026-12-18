#!/usr/bin/env bash
# Fail when the committed src/schema.d.ts differs from what the backend yields now.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
OUT="$tmp/schema.d.ts" bash "$here/scripts/generate.sh"
if ! diff -u "$here/src/schema.d.ts" "$tmp/schema.d.ts"; then
  echo "::error::packages/shared-service-client/src/schema.d.ts is stale. Run: npm run generate -w @foundryx/shared-service-client, then commit it." >&2
  exit 1
fi
echo "client types match app.openapi()"
