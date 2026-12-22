#!/usr/bin/env node
// A PR that changes an exported type file of a package under packages/ must also
// change that package's CHANGELOG.md. Policy: documentation/engineering/package-versioning.md.
// CLI (CI): BASE_SHA=<base> [PR_LABELS=a,b] [PR_BODY=...] node scripts/check-package-changelog.mjs
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

// The files that make up each package's public API (what its index.d.ts ships).
export const PACKAGES = {
  'packages/workflow-builder': ['types/index.d.ts', 'src/types.ts', 'src/index.ts', 'src/key-adapter.ts'],
  'packages/lead-capture': ['types/index.d.ts', 'src/types.ts', 'src/index.ts', 'src/key-adapter.ts', 'src/messages.ts'],
  'packages/shared-service-client': ['src/schema.ts', 'src/transport.ts', 'src/index.ts'],
};

export const SKIP_LABEL = 'skip-changelog';
const SKIP_LINE = /^\s*\[skip-changelog\]\s*$/m;

export function checkChangelog({ changedFiles, labels = [], body = '' }) {
  if (labels.includes(SKIP_LABEL) || SKIP_LINE.test(body)) return { ok: true, problems: [] };
  const changed = new Set(changedFiles);
  const problems = [];
  for (const [dir, typeFiles] of Object.entries(PACKAGES)) {
    const touched = typeFiles.map((f) => `${dir}/${f}`).filter((f) => changed.has(f));
    if (touched.length === 0 || changed.has(`${dir}/CHANGELOG.md`)) continue;
    problems.push(
      `${touched.join(', ')} changed but ${dir}/CHANGELOG.md did not. ` +
        `Add a line under "Unreleased" (Added, Changed, Deprecated, Removed or Fixed). ` +
        `Not a public change? Add the "${SKIP_LABEL}" label or a line "[${SKIP_LABEL}]" to the PR description.`,
    );
  }
  return { ok: problems.length === 0, problems };
}

function main() {
  const base = process.env.BASE_SHA;
  if (!base) {
    console.log('BASE_SHA not set (not a pull request): nothing to check.');
    return 0;
  }
  const out = execFileSync('git', ['diff', '--name-only', base, 'HEAD'], { encoding: 'utf8' });
  const labels = (process.env.PR_LABELS || '').split(',').map((s) => s.trim()).filter(Boolean);
  const { ok, problems } = checkChangelog({
    changedFiles: out.split('\n').filter(Boolean),
    labels,
    body: process.env.PR_BODY || '',
  });
  for (const p of problems) console.log(`::error::${p}`);
  if (ok) console.log('Package changelog check passed.');
  return ok ? 0 : 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) process.exit(main());
