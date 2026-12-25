// @vitest-environment node
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';

// The address of a record page holds the state of the list the record was
// opened from. A list in one of its tabs must not write its own over it (F309).
it("a list in a record's tab leaves the record's address alone", () => {
  const tabs = execFileSync('git', ['ls-files', '*-tab.tsx'], { encoding: 'utf8' }).split('\n').filter(Boolean);
  const lists = tabs.flatMap((file) =>
    (readFileSync(file, 'utf8').match(/<ResourceList\b[\s\S]*?\/>/g) ?? []).map((tag) => ({ file, tag })),
  );
  expect(lists.length).toBeGreaterThan(0);
  expect(lists.filter(({ tag }) => !/hideHeader|restoreFromCtx=\{false\}/.test(tag))).toEqual([]);
});
