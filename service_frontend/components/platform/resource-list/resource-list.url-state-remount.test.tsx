/**
 * Crew pass ffa60e3f (#259): a list that is unmounted and mounted again on the
 * same page (Lead Capture Delivery: Pull only, then "Push to my system")
 * restored the PAGE-LOAD search / sort / filter instead of the current ones.
 *
 * Cause: Next's `useSearchParams()` never sees the list's own writes (they
 * carry Next's `__NA` marker, so Next treats them as its own). Writing with a
 * null state instead (9a7a7a34) made Next run a router RESTORE on every list
 * write, which discards a click navigation still loading (crew pass 9a7a7a34).
 * So: the list keeps writing as the router's own entry, and a remount restores
 * from the list's own last write. The stand-in below applies Next's rule
 * (`app-router.js`): a write without `__NA` updates the router's search params
 * (and would dispatch a restore).
 */
import type { ColumnDef } from '@tanstack/react-table';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FxResourceList } from '@/components/fx/list/fx-resource-list';
import { decodeListQuery, encodeListQuery } from '@/lib/list-context';
import { writeListUrlState } from '@/lib/list-url-state';
import { ResourceList } from './resource-list';
import type { ResourceListConfig } from './types';

let routerSearch = new URLSearchParams();
let routerRestores = 0;

vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ push: vi.fn(), prefetch: vi.fn(), replace: vi.fn() })),
  useSearchParams: vi.fn(() => routerSearch),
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
vi.mock('@/providers/import-activity-provider', () => ({
  useImportActivity: () => ({ openImport: vi.fn() }),
}));

interface Row {
  id: string;
  name: string;
}

const fetcher = vi.fn();
const oneRow = async () => ({ data: [{ id: 'r1', name: 'Alpha' }], total: 1, page: 0 });

function config(): ResourceListConfig<Row> {
  const columns: ColumnDef<Row>[] = [{ id: 'name', header: 'Name', cell: ({ row }) => row.original.name }];
  return {
    viewKey: 'records.list',
    columns,
    getRowId: (r) => r.id,
    rowHref: () => '#',
    fetcher,
    exporter: async () => '',
    filterFields: [],
    exportColumns: [],
    actions: [],
    searchPlaceholder: 'Search records',
    urlState: true,
  };
}

const realReplaceState = window.history.replaceState.bind(window.history);
let replaceSpy: { mockRestore: () => void } | null = null;

beforeEach(() => {
  vi.clearAllMocks();
  fetcher.mockImplementation(oneRow);
  routerRestores = 0;
  const loadQuery = { page: 0, pageSize: 25, search: 'old', sort: null, filter: null, statusView: 'active' as const };
  const ctx = encodeListQuery(loadQuery);
  routerSearch = new URLSearchParams({ ctx });
  // The page as Next leaves it: its own state marker on the history entry.
  realReplaceState({ __NA: true }, '', `/records?ctx=${encodeURIComponent(ctx)}`);
  // Next's rule: a write carrying `__NA` is the router's own; any other write
  // updates what `useSearchParams()` returns.
  replaceSpy = vi.spyOn(window.history, 'replaceState').mockImplementation((data, unused, url) => {
    const marker = (data as { __NA?: boolean } | null)?.__NA;
    if (!marker && url) {
      routerRestores += 1; // Next: ACTION_RESTORE, which drops a pending navigation
      routerSearch = new URL(String(url), window.location.href).searchParams;
    }
    realReplaceState({ ...(data as object), __NA: true }, unused, url);
  });
});

afterEach(() => {
  replaceSpy?.mockRestore();
});

describe('ResourceList URL state survives a remount', () => {
  it.each([
    ['the current look', ResourceList],
    ['the new look', FxResourceList],
  ])('%s opens clean for another source on the same page (Leads)', async (look, List) => {
    const own = { ...config(), viewKey: `leads.${look}` };
    const first = render(<List config={own} />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    first.unmount();
    fetcher.mockClear();
    // The router is already on the new source; Next changes the address bar after the render.
    routerSearch = new URLSearchParams({ source: 'b' });
    render(<List config={own} />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    expect(fetcher.mock.calls[0][0].search).toBe('');
  });

  it.each([
    ['the current look', ResourceList],
    ['the new look', FxResourceList],
  ])('%s remembers what it wrote to the address itself (F309)', async (look, List) => {
    const own = { ...config(), viewKey: `records.${look}` };
    const first = render(<List config={own} />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    first.unmount();
    fetcher.mockClear();
    routerSearch = new URLSearchParams(); // the router never saw the list's own write
    render(<List config={own} />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    expect(fetcher.mock.calls[0][0].search).toBe('old');
  });

  it.each([
    ['the current look', ResourceList],
    ['the new look', FxResourceList],
  ])('%s opens a list mounted again with its own last state (F309)', async (_look, List) => {
    // Document types: saving mounts the list again, and the router still knows the page-load address.
    const now = { page: 0, pageSize: 25, search: 'new', sort: null, filter: null, statusView: 'active' as const };
    writeListUrlState('records.list', encodeListQuery(now));
    render(<List config={config()} />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    expect(fetcher.mock.calls[0][0].search).toBe('new');
  });

  it('a list mounted again (Pull only -> Push) restores the CURRENT search, not the page-load one', async () => {
    const user = userEvent.setup();
    const first = render(<ResourceList config={config()} hideHeader restoreFromCtx />);
    const search = await screen.findByPlaceholderText('Search records');
    expect(search).toHaveValue('old');

    await user.clear(search);
    await user.type(search, 'new');
    // The list has written its new state to the address bar.
    await waitFor(() => expect(decodeListQuery(new URLSearchParams(window.location.search).get('ctx'))?.search).toBe('new'));

    // Pull only: the list goes away; "Push to my system": it comes back.
    first.unmount();
    await act(async () => {
      render(<ResourceList config={config()} hideHeader restoreFromCtx />);
    });
    expect(await screen.findByPlaceholderText('Search records')).toHaveValue('new');
  });

  it("the list's own address-bar writes never run a router restore (a pending click is never dropped)", async () => {
    const user = userEvent.setup();
    render(<ResourceList config={config()} hideHeader restoreFromCtx />);
    const search = await screen.findByPlaceholderText('Search records');
    await user.clear(search);
    await user.type(search, 'abc');
    await waitFor(() => expect(decodeListQuery(new URLSearchParams(window.location.search).get('ctx'))?.search).toBe('abc'));
    expect(routerRestores).toBe(0);
  });

  it('a different list mounting while the address bar still holds this one (navigation in flight) does not take its state', async () => {
    const user = userEvent.setup();
    const first = render(<ResourceList config={config()} hideHeader restoreFromCtx />);
    const search = await screen.findByPlaceholderText('Search records');
    await user.clear(search);
    await user.type(search, 'mine');
    await waitFor(() => expect(decodeListQuery(new URLSearchParams(window.location.search).get('ctx'))?.search).toBe('mine'));
    first.unmount();
    // The next page's list renders before the address bar moves: the router
    // already knows the NEW url (no ctx).
    routerSearch = new URLSearchParams();
    await act(async () => {
      render(<ResourceList config={{ ...config(), viewKey: 'other.list' }} hideHeader restoreFromCtx />);
    });
    expect(await screen.findByPlaceholderText('Search records')).toHaveValue('');
  });

  it(
    'a click on the sidebar link of this same list keeps ctx, even when the route takes longer than 3 s',
    async () => {
      // Crew pass f39cccdf / c33ff4f2: Next's same-path navigation replaced the
      // URL without ctx while the list stayed mounted; the 3 s watch missed a
      // route that landed later (slow copies, phones). The "link" below acts as
      // Next's Link: its own onClick runs, then it navigates unless the click
      // was already default-prevented; the route lands 3.5 s later.
      const user = userEvent.setup();
      const ownOnClick = vi.fn();
      render(
        <>
          <a
            href="/records"
            onClick={(e) => {
              ownOnClick();
              if (e.defaultPrevented) return;
              e.preventDefault();
              setTimeout(() => realReplaceState({ __NA: true }, '', '/records'), 3500);
            }}
          >
            Records link
          </a>
          <a href="/other" onClick={(e) => e.preventDefault()}>
            Other link
          </a>
          <ResourceList config={config()} hideHeader restoreFromCtx />
        </>,
      );
      const search = await screen.findByPlaceholderText('Search records');
      await user.clear(search);
      await user.type(search, 'kept');
      await waitFor(() =>
        expect(decodeListQuery(new URLSearchParams(window.location.search).get('ctx'))?.search).toBe('kept'),
      );

      await user.click(screen.getByText('Records link'));
      expect(ownOnClick).toHaveBeenCalledTimes(1); // the link's own handlers still run
      await new Promise((r) => setTimeout(r, 3800));

      expect(decodeListQuery(new URLSearchParams(window.location.search).get('ctx'))?.search).toBe('kept');
      expect(screen.getByPlaceholderText('Search records')).toHaveValue('kept');

      // A link to another page is never touched.
      const other = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 });
      const spy = vi.spyOn(other, 'preventDefault');
      screen.getByText('Other link').dispatchEvent(other);
      expect(spy).toHaveBeenCalledTimes(1); // only its own handler
    },
    10000,
  );
});
