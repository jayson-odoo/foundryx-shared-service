// Run with: node --test scripts/check-package-changelog.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { checkChangelog } from './check-package-changelog.mjs';

const WB = 'packages/workflow-builder';
const LC = 'packages/lead-capture';
const CL = 'packages/shared-service-client';

test('a diff touching neither package passes', () => {
  const r = checkChangelog({ changedFiles: ['service_backend/app/main.py', 'README.md'] });
  assert.equal(r.ok, true);
  assert.deepEqual(r.problems, []);
});

test('a type change in workflow-builder without its CHANGELOG fails and names the file', () => {
  const r = checkChangelog({ changedFiles: [`${WB}/types/index.d.ts`] });
  assert.equal(r.ok, false);
  assert.equal(r.problems.length, 1);
  assert.match(r.problems[0], /packages\/workflow-builder\/CHANGELOG\.md/);
  assert.match(r.problems[0], /types\/index\.d\.ts/);
  assert.match(r.problems[0], /skip-changelog/);
});

test('the same type change with its CHANGELOG passes', () => {
  const r = checkChangelog({ changedFiles: [`${WB}/types/index.d.ts`, `${WB}/CHANGELOG.md`] });
  assert.equal(r.ok, true);
});

test('a type change in shared-service-client without its CHANGELOG fails', () => {
  const r = checkChangelog({ changedFiles: [`${CL}/src/schema.ts`] });
  assert.equal(r.ok, false);
  assert.match(r.problems[0], /packages\/shared-service-client\/CHANGELOG\.md/);
});

test('the other package CHANGELOG does not satisfy the rule', () => {
  const r = checkChangelog({ changedFiles: [`${CL}/src/schema.ts`, `${WB}/CHANGELOG.md`] });
  assert.equal(r.ok, false);
});

test('a non-type change (tests, scripts, build) passes without a CHANGELOG', () => {
  const r = checkChangelog({
    changedFiles: [`${WB}/test/render.test.tsx`, `${WB}/scripts/build.mjs`, `${CL}/src/transport.test.ts`],
  });
  assert.equal(r.ok, true);
});

test('both packages changed: one problem per package missing its CHANGELOG', () => {
  const r = checkChangelog({
    changedFiles: [`${WB}/src/types.ts`, `${CL}/src/transport.ts`, `${CL}/CHANGELOG.md`],
  });
  assert.equal(r.ok, false);
  assert.equal(r.problems.length, 1);
  assert.match(r.problems[0], /workflow-builder/);
});

test('the skip-changelog label waives the check', () => {
  const r = checkChangelog({ changedFiles: [`${WB}/types/index.d.ts`], labels: ['skip-changelog'] });
  assert.equal(r.ok, true);
});

test('a [skip-changelog] line in the PR body waives the check', () => {
  const body = 'Fixes a comment.\n\n[skip-changelog]\n';
  const r = checkChangelog({ changedFiles: [`${WB}/types/index.d.ts`], body });
  assert.equal(r.ok, true);
});

test('the phrase inside a sentence does not waive the check', () => {
  const body = 'I did not use [skip-changelog] here, honest.';
  const r = checkChangelog({ changedFiles: [`${WB}/types/index.d.ts`], body });
  assert.equal(r.ok, false);
});

test('the words of the lead capture package are part of its public API', () => {
  const file = `${LC}/src/messages.ts`;
  assert.equal(checkChangelog({ changedFiles: [file] }).ok, false);
  assert.equal(checkChangelog({ changedFiles: [file, `${LC}/CHANGELOG.md`] }).ok, true);
});
