import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

/**
 * F15: `lib/csv.ts` is the one place that writes a CSV cell, because it is the
 * place that stops a typed formula. Doubling quotes anywhere else is a second,
 * unguarded writer. Mocks never reach a user.
 */
const ROOT = join(__dirname, '..');
const PACKAGES = join(ROOT, '..', 'packages');
const SKIP = new Set(['node_modules', '.next', 'dist', 'public', 'test-results']);
const QUOTE_DOUBLING = /replace(All)?\(\s*(\/"\/g|'"'|`"`)\s*,\s*('""'|`""`)\s*\)/;

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    if (SKIP.has(entry.name)) return [];
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) && !/\.(test|mock)\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

describe('CSV cells', () => {
  it('are written by lib/csv.ts only', () => {
    const writers = [...sources(ROOT), ...sources(PACKAGES)]
      .filter((path) => QUOTE_DOUBLING.test(readFileSync(path, 'utf8')))
      .map((path) => relative(ROOT, path));
    expect(writers).toEqual(['lib/csv.ts']);
  });
});
