#!/usr/bin/env bash
# Publish every workspace package whose version has no GitHub release yet.
# A package's release is named <package>-v<version> (scope slash dropped) and
# carries the packed .tgz. Re-running a push is safe: an existing release is skipped.
# DRY_RUN=1 packs and prints, creates nothing. Needs gh with GH_TOKEN, and npm.
set -euo pipefail
cd "$(dirname "$0")/.."
dry="${DRY_RUN:-0}"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
for pkg_json in packages/*/package.json; do
  dir="$(dirname "$pkg_json")"
  name="$(node -p "require('./$pkg_json').name")"
  version="$(node -p "require('./$pkg_json').version")"
  private="$(node -p "require('./$pkg_json').private === true")"
  [ "$private" = "true" ] && continue
  tag="$(echo "${name#@}" | tr '/' '-')-v${version}"
  if gh release view "$tag" >/dev/null 2>&1; then
    echo "skip $name@$version: release $tag exists"
    continue
  fi
  npm pack -w "$name" --pack-destination "$out" >/dev/null
  tgz="$(ls "$out"/*.tgz | head -1)"
  if [ "$dry" = "1" ]; then
    echo "would publish $name@$version as release $tag with $(basename "$tgz")"
  else
    repo="${GITHUB_REPOSITORY:-jayson-odoo/foundryx-shared-service}"
    notes="$name $version. What changed: https://github.com/$repo/blob/main/$dir/CHANGELOG.md
Install: npm install <this release's $(basename "$tgz") download address>"
    gh release create "$tag" "$tgz" --title "$tag" --notes "$notes"
    echo "published $name@$version as release $tag"
  fi
  rm -f "$out"/*.tgz
done
