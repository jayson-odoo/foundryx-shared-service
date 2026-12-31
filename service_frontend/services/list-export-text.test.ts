import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';
import type { ListQuery } from '@/types/resource';
import { realDocumentService } from './document-service.real';

vi.mock('next-auth/react', () => ({ getSession: vi.fn(async () => null), signOut: vi.fn() }));

afterEach(() => vi.unstubAllGlobals());

const QUERY: ListQuery = { page: 0, pageSize: 25, search: '', sort: null, filter: null, statusView: 'active' };
const JOB = { id: 'j1', filename: 'list.csv', status: 'pending', fileCount: 1, error: null, createdAt: '2026-12-29T00:00:00Z', readyAt: null };

it.each([
  ['Document types', '/documents/types/export', () => realDocumentService.exportTypes(QUERY, ['name'])],
  ['Shared links', '/documents/shares/export', () => realDocumentService.exportShares(QUERY, ['name'], 'active')],
])('%s: Export starts the job and hands it back', async (_list, path, run) => {
  const fetched = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => Response.json(JOB, { status: 202 }));
  vi.stubGlobal('fetch', fetched);
  await expect(run()).resolves.toEqual(JOB);
  expect(fetched.mock.calls[0][0]).toContain(path);
  expect(fetched.mock.calls[0][1]?.method).toBe('POST');
});

// A job start answers JSON and is typed as an object; text asked for as
// `apiFetch<string>` is a file read as JSON, which always fails.
it('no service asks the JSON client for text', () => {
  const asJson = readdirSync(__dirname)
    .filter((f) => /\.tsx?$/.test(f) && !f.includes('.test.'))
    .filter((f) => readFileSync(join(__dirname, f), 'utf8').includes('apiFetch<string>('));
  expect(asJson).toEqual([]);
});
