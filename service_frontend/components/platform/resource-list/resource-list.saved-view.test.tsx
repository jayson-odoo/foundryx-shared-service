/**
 * What a list remembers per user: its sort (F1165, rule L26) and, apart from
 * the desktop ones, its phone column widths (F1160: on a phone the first column
 * stays at the left edge, so a wide desktop width covered every other column).
 */
import type { ColumnDef } from '@tanstack/react-table';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useSearchParams } from 'next/navigation';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { encodeListQuery } from '@/lib/list-context';
import type { ListQuery, ViewPreferences } from '@/types/resource';
import { ResourceList } from './resource-list';
import type { ResourceListConfig } from './types';

const { get, save } = vi.hoisted(() => ({ get: vi.fn(), save: vi.fn() }));
vi.mock('@/services/preferences-service', () => ({ preferencesService: { get, save } }));
vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ push: vi.fn(), prefetch: vi.fn() })),
  useSearchParams: vi.fn(() => new URLSearchParams()),
  usePathname: vi.fn(() => '/records'),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/terminology-service', () => ({
  terminologyService: { getTerminology: vi.fn().mockResolvedValue({}) },
}));
vi.mock('@/providers/import-activity-provider', () => ({ useImportActivity: () => ({ openImport: vi.fn() }) }));

interface Row {
  id: string;
}
const fetcher = vi.fn(async (_query: ListQuery) => ({ data: [{ id: 'r1' }], total: 1, page: 0 }));
const column = (id: string, title: string, enableSorting = true): ColumnDef<Row> => ({
  id,
  accessorFn: (r) => r.id,
  header: ({ column: c }) => <DataGridColumnHeader title={title} column={c} />,
  cell: () => `${id}-cell`,
  size: 150,
  enableSorting,
});
const config: ResourceListConfig<Row> = {
  viewKey: 'records.list',
  columns: [column('name', 'Name'), column('city', 'City'), column('note', 'Note', false)],
  getRowId: (r) => r.id,
  rowHref: () => '#',
  fetcher,
  exporter: async () => '',
  filterFields: [],
  exportColumns: [],
  actions: [],
  defaultSort: { id: 'name', desc: false },
};
const saved = (prefs: Partial<ViewPreferences>) => get.mockResolvedValue({ order: [], widths: {}, hidden: [], ...prefs });
const lastSort = () => fetcher.mock.calls[fetcher.mock.calls.length - 1][0].sort;
const width = (title: string) => screen.getByText(title).closest('th')?.style.width;

const realMatchMedia = window.matchMedia;
const phone = () => {
  window.matchMedia = (query: string) =>
    ({ ...realMatchMedia(query), matches: /max-width: 639px/.test(query) }) as MediaQueryList;
};

beforeEach(() => {
  vi.clearAllMocks();
  get.mockResolvedValue(null);
  vi.mocked(useSearchParams).mockReturnValue(new URLSearchParams() as unknown as ReturnType<typeof useSearchParams>);
});
afterEach(() => {
  window.matchMedia = realMatchMedia;
});

describe('a list keeps its sort', () => {
  it('opens with the sort this user left', async () => {
    saved({ sort: { id: 'city', desc: true } });
    render(<ResourceList config={config} />);
    await waitFor(() => expect(lastSort()).toEqual({ id: 'city', desc: true }));
  });

  it('saves a new sort', async () => {
    render(<ResourceList config={config} />);
    await screen.findByText('city-cell');
    fireEvent.click(screen.getByRole('button', { name: /City/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][0]).toBe('records.list');
    expect(save.mock.calls[0][1].sort).toEqual({ id: 'city', desc: false });
  });

  it('a sort chosen before the preferences arrive wins over the saved one, and is saved', async () => {
    let arrive: (prefs: ViewPreferences) => void = () => undefined;
    get.mockReturnValue(new Promise((resolve) => (arrive = resolve)));
    render(<ResourceList config={config} />);
    await screen.findByText('city-cell');
    fireEvent.click(screen.getByRole('button', { name: /City/ }));
    await waitFor(() => expect(lastSort()).toEqual({ id: 'city', desc: false }));
    arrive({ order: [], widths: {}, hidden: [], sort: { id: 'name', desc: true } });
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.lastCall?.[1].sort).toEqual({ id: 'city', desc: false });
    expect(lastSort()).toEqual({ id: 'city', desc: false });
  });

  it.each([
    ['a column that is gone', { id: 'gone', desc: false }],
    ['a column that cannot be sorted', { id: 'note', desc: false }],
  ])('ignores %s', async (_name, sort) => {
    saved({ sort });
    render(<ResourceList config={config} />);
    await screen.findByText('city-cell');
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(lastSort()).toEqual({ id: 'name', desc: false });
  });

  it('Back and a shared link keep the sort of the link', async () => {
    saved({ sort: { id: 'city', desc: true } });
    const ctx = encodeListQuery({ page: 0, pageSize: 25, sort: { id: 'name', desc: true } });
    vi.mocked(useSearchParams).mockReturnValue(
      new URLSearchParams({ ctx }) as unknown as ReturnType<typeof useSearchParams>,
    );
    render(<ResourceList config={config} />);
    await screen.findByText('city-cell');
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(lastSort()).toEqual({ id: 'name', desc: true });
  });
});

describe('column widths', () => {
  it('desktop: the saved width', async () => {
    saved({ widths: { name: 600 }, phoneWidths: { name: 120 } });
    render(<ResourceList config={config} />);
    await waitFor(() => expect(width('Name')).toContain('600'));
  });

  it('phone: never the desktop width; its own, else the default', async () => {
    phone();
    saved({ widths: { city: 600, note: 500 }, phoneWidths: { note: 130 } });
    render(<ResourceList config={config} />);
    await waitFor(() => expect(width('Note')).toContain('130'));
    expect(width('City')).toContain('150');
  });

  // It stays in view: 341 px of table must still show a whole time (155 px) next to it and the row menu (60 px).
  it('phone: the column that stays in view starts narrow, whichever it is', async () => {
    phone();
    render(<ResourceList config={config} />);
    await waitFor(() => expect(width('Name')).toContain('120'));
    expect(width('City')).toContain('150');
  });

  it('phone: it follows the saved order and hidden columns', async () => {
    phone();
    saved({ order: ['name', 'note', 'city'], hidden: ['name'] });
    render(<ResourceList config={config} />);
    await waitFor(() => expect(width('Note')).toContain('120'));
    expect(width('City')).toContain('150');
  });

  it('phone: a width chosen on the phone wins', async () => {
    phone();
    saved({ phoneWidths: { name: 200 } });
    render(<ResourceList config={config} />);
    await waitFor(() => expect(width('Name')).toContain('200'));
  });

  it('desktop: the first column keeps its own width', async () => {
    render(<ResourceList config={config} />);
    await screen.findByText('name-cell');
    expect(width('Name')).toContain('150');
  });
});
