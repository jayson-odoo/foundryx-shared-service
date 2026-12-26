import type { ColumnDef } from '@tanstack/react-table';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { decodeListQuery } from '@/lib/list-context';
import { ResourceList } from './resource-list';
import type { ResourceListConfig } from './types';

vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ push: vi.fn(), prefetch: vi.fn(), replace: vi.fn() })),
  useSearchParams: vi.fn(() => new URLSearchParams(window.location.search)),
  usePathname: vi.fn(() => '/records'),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/preferences-service', () => ({
  preferencesService: { get: vi.fn().mockResolvedValue(null), save: vi.fn().mockResolvedValue(undefined) },
}));
vi.mock('@/services/terminology-service', () => ({
  terminologyService: { getTerminology: vi.fn().mockResolvedValue({}) },
}));
vi.mock('@/providers/import-activity-provider', () => ({ useImportActivity: () => ({ openImport: vi.fn() }) }));

interface Row {
  id: string;
  name: string;
}

const columns: ColumnDef<Row>[] = [{ id: 'name', header: 'Name', cell: ({ row }) => row.original.name }];
// A plain list: it does not ask for `urlState`.
const config: ResourceListConfig<Row> = {
  viewKey: 'zzt.records',
  columns,
  getRowId: (r) => r.id,
  rowHref: () => '#',
  fetcher: vi.fn(async () => ({ data: [{ id: 'r1', name: 'Alpha' }], total: 1, page: 0 })),
  exporter: async () => '',
  filterFields: [],
  exportColumns: [],
  actions: [],
  searchPlaceholder: 'Search records',
};

const inAddress = () => decodeListQuery(new URLSearchParams(window.location.search).get('ctx') ?? '');

describe('a list keeps its state in the address (F309)', () => {
  beforeEach(() => window.history.replaceState(null, '', '/records'));

  it('a list on its own page opens as it was after a reload', async () => {
    const { unmount } = render(<ResourceList config={config} />);
    await userEvent.type(await screen.findByPlaceholderText('Search records'), 'alp');
    await waitFor(() => expect(inAddress()?.search).toBe('alp'));
    unmount(); // the reload: only the address is left
    render(<ResourceList config={config} />);
    expect(await screen.findByPlaceholderText('Search records')).toHaveValue('alp');
  });

  it('a list of personal data keeps its search text out of the address, and only that', async () => {
    render(<ResourceList config={{ ...config, searchInAddress: false }} />);
    await userEvent.type(await screen.findByPlaceholderText('Search records'), 'alp');
    await waitFor(() => expect(vi.mocked(config.fetcher).mock.lastCall?.[0].search).toBe('alp'));
    expect(inAddress()).toMatchObject({ page: 0 });
    expect(inAddress()?.search).toBeUndefined();
  });

  it("a list inside a record's tab leaves the record's address alone", async () => {
    render(<ResourceList config={config} hideHeader />);
    await userEvent.type(await screen.findByPlaceholderText('Search records'), 'alp');
    await waitFor(() => expect(vi.mocked(config.fetcher).mock.lastCall?.[0].search).toBe('alp'));
    expect(window.location.search).toBe('');
  });
});
