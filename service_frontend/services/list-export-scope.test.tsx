import { render } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import type { ListQuery } from '@/types/resource';

const apiFetchText = vi.hoisted(() => vi.fn<(path: string) => Promise<string>>(async () => ''));
const lists = vi.hoisted(
  () => [] as Array<{ exporter: (q: ListQuery, columns: string[], ids?: string[]) => Promise<string> }>,
);
vi.mock('@/lib/api-client', async (orig) => ({
  ...(await orig<typeof import('@/lib/api-client')>()),
  apiFetchText,
}));
vi.mock('next-auth/react', () => ({
  getSession: vi.fn(async () => null),
  useSession: () => ({ data: { user: { timezone: 'Asia/Kuala_Lumpur' } }, status: 'authenticated' }),
}));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock('@/components/common/require-permission', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('@/components/platform/resource-list', () => ({
  ResourceList: ({ config }: { config: (typeof lists)[number] }) => {
    lists.push(config);
    return null;
  },
}));

import SharesPage from '@/app/(protected)/documents/shares/page';
import TypesPage from '@/app/(protected)/documents/types/page';

const QUERY: ListQuery = {
  page: 0, pageSize: 25, search: 'plan', sort: { id: 'name', desc: true }, filter: null, statusView: 'trashed',
};

beforeEach(() => {
  lists.length = 0;
  apiFetchText.mockClear();
});

async function asked(page: React.ReactElement) {
  render(page);
  await lists[0].exporter(QUERY, ['name', 'x'], ['r1', 'r2']);
  return Object.fromEntries(new URL(apiFetchText.mock.calls[0][0], 'http://t').searchParams);
}

const CHOICE = { ids: 'r1,r2', columns: 'name,x', search: 'plan', sort_by: 'name', sort_dir: 'desc' };

it('Document types: the export asks for the ticked rows, columns and search', async () => {
  expect(await asked(<TypesPage />)).toMatchObject(CHOICE);
});

it('Shared links: the same, plus the view and the zone the days are read in', async () => {
  expect(await asked(<SharesPage />)).toMatchObject({ ...CHOICE, segment: 'revoked', timezone: 'Asia/Kuala_Lumpur' });
});
