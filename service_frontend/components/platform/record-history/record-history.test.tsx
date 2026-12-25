/**
 * The shared History view (owner standing rule: every tracked action on a
 * record shows in its History - who, on behalf of, when, plain action,
 * old -> new). First adopter: the operator feedback record (crew pass c4572865).
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useRouter, useSearchParams } from 'next/navigation';
import type { ListQuery } from '@/types/resource';
import type { HistoryEntry } from '@/types/record-history';
import { historyPage, RecordHistory, type HistorySource } from './record-history';

const { requestFile } = vi.hoisted(() => ({ requestFile: vi.fn() }));
vi.mock('@/components/platform/document-drive/downloads-manager', () => ({ useDownloads: () => ({ requestFile }) }));

vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ push: vi.fn(), prefetch: vi.fn() })),
  useSearchParams: vi.fn(() => new URLSearchParams()),
  usePathname: vi.fn(() => '/feedback/i-1'),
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
vi.mock('@/hooks/use-datetime', () => {
  // One object for every render, as the real hook gives: a new one makes the list ask again.
  const formats = { formatDmyDateTime: (v: string) => `DT:${v.slice(0, 10)}`, formatDmyDate: (v: string) => v.slice(0, 10) };
  return { useDatetime: () => formats };
});

const rows: HistoryEntry[] = [
  { id: 'h-2', at: '2026-11-17T06:00:00Z', who: 'Admin Ada', onBehalfOf: 'Staff Sam', action: 'Follower added', from: null, to: 'Manager B' },
  { id: 's-1', at: '2026-11-16T06:00:00Z', who: null, onBehalfOf: null, action: 'Status changed', from: 'New', to: 'Triaged' },
];

beforeEach(() => {
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), prefetch: vi.fn() } as unknown as ReturnType<typeof useRouter>);
  vi.mocked(useSearchParams).mockReturnValue(new URLSearchParams() as unknown as ReturnType<typeof useSearchParams>);
});

describe('RecordHistory', () => {
  it('lists who, on behalf of, when, action, from, to; unknown values read "-"', async () => {
    render(<RecordHistory viewKey="t.history" load={() => Promise.resolve(rows)} />);
    await screen.findByText('Follower added');
    const table = screen.getByRole('table');
    const first = within(table).getByText('Follower added').closest('tr') as HTMLElement;
    expect(within(first).getByText('Admin Ada')).toBeInTheDocument();
    expect(within(first).getByText('Staff Sam')).toBeInTheDocument();
    expect(within(first).getByText('Manager B')).toBeInTheDocument();
    expect(within(first).getByText('DT:2026-11-17')).toBeInTheDocument();
    const status = within(table).getByText('Status changed').closest('tr') as HTMLElement;
    expect(within(status).getByText('New')).toBeInTheDocument();
    expect(within(status).getByText('Triaged')).toBeInTheDocument();
    expect(within(status).getAllByText('-').length).toBeGreaterThan(0);
  });

  it('has the standard toolbar: search, filters, columns, export; no Create', async () => {
    render(<RecordHistory viewKey="t.history" load={() => Promise.resolve(rows)} />);
    await screen.findByRole('table');
    expect(screen.getByRole('button', { name: /filters/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Create' })).toBeNull();
  });

  it('an empty history says so', async () => {
    render(<RecordHistory viewKey="t.history" load={() => Promise.resolve([])} />);
    expect(await screen.findByText('No history yet.')).toBeInTheDocument();
  });

  it('a failed load offers Try again', async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error('boom')).mockResolvedValue(rows);
    render(<RecordHistory viewKey="t.history" load={load} />);
    const retry = await screen.findByRole('button', { name: 'Try again' });
    retry.click();
    expect(await screen.findByText('Follower added')).toBeInTheDocument();
  });
});

describe('RecordHistory on a paged source (F1165)', () => {
  const source = (over: Partial<HistorySource> = {}): HistorySource => ({
    fetchPage: vi.fn(async (q) => ({ data: [rows[0]], total: 60, page: q.page })),
    actions: ['Follower added', 'Status changed'],
    exportFile: vi.fn(async () => 'blob:made-up'),
    exportFilename: 'Designer history.xlsx',
    ...over,
  });

  it('asks the server for one page, then the next one', async () => {
    const s = source();
    render(<RecordHistory viewKey="t.paged" source={s} />);
    await screen.findByText('Follower added');
    expect(vi.mocked(s.fetchPage).mock.calls[0][0]).toMatchObject({ page: 0, pageSize: 25 });
    fireEvent.click(screen.getByRole('button', { name: '2' }));
    await waitFor(() => expect(vi.mocked(s.fetchPage).mock.lastCall?.[0]).toMatchObject({ page: 1 }));
  });

  it('a failed load says so and offers Try again, never an empty history', async () => {
    let down = true;
    const fetchPage = vi.fn(async () => {
      if (down) throw new Error('boom');
      return { data: [rows[0]], total: 1, page: 0 };
    });
    render(<RecordHistory viewKey="t.paged" source={source({ fetchPage })} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the history.');
    // A failure must not make the list ask again and again by itself.
    await act(() => new Promise((r) => setTimeout(r, 600)));
    expect(fetchPage).toHaveBeenCalledTimes(1);
    down = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('Follower added')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it('an old request that fails late does not replace the rows on screen', async () => {
    let fail: (err: Error) => void = () => undefined;
    const fetchPage = vi.fn()
      .mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
      .mockResolvedValue({ data: [rows[0]], total: 1, page: 0 });
    render(<RecordHistory viewKey="t.paged" source={source({ fetchPage })} />);
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(1));
    fireEvent.focus(window);
    await screen.findByText('Follower added');
    await act(async () => fail(new Error('timeout')));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('Follower added')).toBeInTheDocument();
  });

  it('a search the server refuses can be cleared, and the message goes', async () => {
    const fetchPage = vi.fn(async (q: ListQuery) => {
      if (q.search) throw new Error('too long');
      return { data: [rows[0]], total: 1, page: 0 };
    });
    render(<RecordHistory viewKey="t.paged" source={source({ fetchPage })} />);
    await screen.findByText('Follower added');
    fireEvent.change(screen.getByPlaceholderText('Search history…'), { target: { value: 'x'.repeat(101) } });
    await screen.findByRole('alert');
    fireEvent.change(screen.getByPlaceholderText('Search history…'), { target: { value: '' } });
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(screen.getByText('Follower added')).toBeInTheDocument();
  });

  it('Export puts an Excel file in My downloads, with the columns and search on screen', async () => {
    const s = source();
    render(<RecordHistory viewKey="t.paged" source={s} />);
    await screen.findByText('Follower added');
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: /export|download/i }));
    await waitFor(() => expect(requestFile).toHaveBeenCalledTimes(1));
    const file = requestFile.mock.calls[0][0];
    expect(file.filename).toBe('Designer history.xlsx');
    expect(s.exportFile).not.toHaveBeenCalled(); // made when it is downloaded
    await expect(file.resolve()).resolves.toBe('blob:made-up');
    expect(s.exportFile).toHaveBeenCalledWith(
      expect.objectContaining({ pageSize: 25 }),
      ['at', 'who', 'onBehalfOf', 'action', 'from', 'to'],
      undefined,
    );
  });

  it('a name with a page is a link to it; any other value is text', async () => {
    const linked = { ...rows[0], to: 'Gemini A', toHref: '/settings/integrations/c-1' };
    render(<RecordHistory viewKey="t.paged" source={source({ fetchPage: async () => ({ data: [linked], total: 1, page: 0 }) })} />);
    expect(await screen.findByRole('link', { name: 'Gemini A' })).toHaveAttribute('href', '/settings/integrations/c-1');
    expect(screen.queryByRole('link', { name: 'Admin Ada' })).toBeNull();
  });
});

describe('View full text', () => {
  it('a right-click on a row offers it, and it shows every value in full', async () => {
    const long = `Gemini ${'long name '.repeat(20)}end`;
    render(<RecordHistory viewKey="t.history" load={() => Promise.resolve([{ ...rows[0], to: long }])} />);
    const row = (await screen.findByText('Follower added')).closest('tr') as HTMLElement;
    fireEvent.contextMenu(row);
    fireEvent.click(await screen.findByRole('menuitem', { name: 'View full text' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain(long);
    for (const label of ['When', 'Who', 'On behalf of', 'Action', 'From', 'To']) {
      expect(within(dialog).getByText(label)).toBeInTheDocument();
    }
  });
});

describe('historyPage', () => {
  const q = { page: 0, pageSize: 25 };
  it('newest first by default; filters by action (multi-select) and who', () => {
    expect(historyPage(rows, q).data.map((r) => r.id)).toEqual(['h-2', 's-1']);
    const status = historyPage(rows, {
      ...q,
      filter: { kind: 'group', combinator: 'and', rules: [{ kind: 'condition', field: 'action', operator: 'in', value: ['Status changed'] }] },
    });
    expect(status.data.map((r) => r.id)).toEqual(['s-1']);
    expect(historyPage(rows, { ...q, search: 'ada' }).data.map((r) => r.id)).toEqual(['h-2']);
  });
  it('sorts by when ascending', () => {
    expect(historyPage(rows, { ...q, sort: { id: 'at', desc: false } }).data.map((r) => r.id)).toEqual(['s-1', 'h-2']);
  });
});
