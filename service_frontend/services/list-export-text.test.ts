import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';
import type { ListQuery } from '@/types/resource';
import { realDocumentService } from './document-service.real';

vi.mock('next-auth/react', () => ({ getSession: vi.fn(async () => null), signOut: vi.fn() }));

afterEach(() => vi.unstubAllGlobals());

const QUERY: ListQuery = { page: 0, pageSize: 25, search: '', sort: null, filter: null, statusView: 'active' };
const CSV = 'Name,Max size\r\nZzt type,10\r\n';

it.each([
  ['Document types', '/documents/types/export', () => realDocumentService.exportTypes(QUERY, ['name'])],
  ['Shared links', '/documents/shares/export', () => realDocumentService.exportShares(QUERY, ['name'], 'active')],
])('%s: Export hands back the CSV the server sent', async (_list, path, run) => {
  const fetched = vi.fn<(url: string) => Promise<Response>>(async () => new Response(CSV, { headers: { 'Content-Type': 'text/csv' } }));
  vi.stubGlobal('fetch', fetched);
  await expect(run()).resolves.toBe(CSV);
  expect(fetched.mock.calls[0][0]).toContain(path);
});

// A job start answers JSON and is typed as an object; text asked for as
// `apiFetch<string>` is a file read as JSON, which always fails.
it('no service asks the JSON client for text', () => {
  const asJson = readdirSync(__dirname)
    .filter((f) => /\.tsx?$/.test(f) && !f.includes('.test.'))
    .filter((f) => readFileSync(join(__dirname, f), 'utf8').includes('apiFetch<string>('));
  expect(asJson).toEqual([]);
});
