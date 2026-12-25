import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useRouter, useSearchParams } from 'next/navigation';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createMockAutocountSqlHostService,
  MOCK_NOT_LISTED,
} from '@/services/autocount-sql-host-service.mock';
import type { ListQuery } from '@/types/resource';
import { NotListedServers, notListedPage } from './not-listed-servers';

const { service, can } = vi.hoisted(() => ({
  service: { notListed: vi.fn(), allow: vi.fn() },
  can: vi.fn(() => true),
}));

vi.mock('@/services/autocount-sql-host-service', () => ({ autocountSqlHostService: service }));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can }) }));
vi.mock('@/lib/toast', () => ({ toast: { success: vi.fn(), error: vi.fn(), dismiss: vi.fn() } }));
vi.mock('next/navigation', () => ({
  useRouter: vi.fn(),
  useSearchParams: vi.fn(),
  usePathname: () => '/settings/integrations/x',
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: null, status: 'authenticated' }),
}));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/preferences-service', () => ({
  preferencesService: { get: vi.fn().mockResolvedValue(null), save: vi.fn().mockResolvedValue(undefined) },
}));
vi.mock('@/services/terminology-service', () => ({
  terminologyService: { labels: vi.fn().mockResolvedValue([]) },
}));
vi.mock('@/providers/import-activity-provider', () => ({
  useImportActivity: () => ({ openImport: vi.fn() }),
}));

const QUERY: ListQuery = { page: 0, pageSize: 25 };

beforeEach(() => {
  vi.mocked(useRouter).mockReturnValue({ push: vi.fn(), prefetch: vi.fn() } as unknown as ReturnType<typeof useRouter>);
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams() as unknown as ReturnType<typeof useSearchParams>,
  );
  const mock = createMockAutocountSqlHostService();
  service.notListed.mockImplementation(mock.notListed);
  service.allow.mockReset().mockImplementation(mock.allow);
  can.mockReturnValue(true);
});

describe('NotListedServers', () => {
  it('shows company, connection, server and in use, and Allow takes the row away', async () => {
    const onAllowed = vi.fn();
    render(<NotListedServers onAllowed={onAllowed} />);
    expect(await screen.findByText('Example Trading HQ')).toBeInTheDocument();
    expect(screen.getByText('Main books')).toBeInTheDocument();
    expect(screen.getByText('10.20.30.40:1433')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Allow 10.20.30.40:1433' }));
    expect(service.allow).toHaveBeenCalledWith('conn-1', '10.20.30.40:1433');
    await waitFor(() => expect(screen.queryByText('Main books')).not.toBeInTheDocument());
    expect(onAllowed).toHaveBeenCalledWith('10.20.30.40:1433');
    expect(screen.getByText('Old books')).toBeInTheDocument();
    // Its name was not found: where it points is not known, so no Allow.
    expect(screen.queryByRole('button', { name: /^Allow / })).not.toBeInTheDocument();
  });

  it('gives Allow a 44px box of its own on a touch screen, so a thumb never lands on the next row', async () => {
    render(<NotListedServers onAllowed={vi.fn()} />);
    const [allow] = await screen.findAllByRole('button', { name: /^Allow / });
    expect(allow).toHaveClass('pointer-coarse:h-11', 'pointer-coarse:min-w-11');
  });

  it('starts with the server, the column a phone keeps in view beside Allow', async () => {
    render(<NotListedServers onAllowed={vi.fn()} />);
    await screen.findByText('Main books');
    const titles = screen.getAllByRole('columnheader').map((h) => h.textContent?.trim()).filter(Boolean);
    expect(titles[0]).toBe('Server');
  });

  it('keeps the server fixed on the left at every width, and nobody can hide, move or unpin it', async () => {
    render(<NotListedServers onAllowed={vi.fn()} />);
    const cell = (await screen.findByText(MOCK_NOT_LISTED[0].server)).closest('td')!;
    const head = screen.getAllByRole('columnheader').find((h) => h.textContent?.includes('Server'))!;
    for (const el of [cell, head]) {
      expect(el).toHaveClass('sticky!', 'start-0!');
      // An inline position would win over the class.
      expect(el.style.position).toBe('');
    }
    expect(within(head).queryByLabelText('Drag to reorder')).not.toBeInTheDocument();
    await userEvent.click(within(head).getByRole('button', { name: /Server/ }));
    expect(await screen.findByText('Asc')).toBeInTheDocument();
    expect(screen.queryByText('Pin to left')).not.toBeInTheDocument();
    expect(screen.queryByText('Move to Right')).not.toBeInTheDocument();
    await userEvent.keyboard('{Escape}');
    // Nor can the next column take its place.
    await userEvent.click(screen.getByRole('button', { name: 'Company' }));
    expect(await screen.findByRole('menuitem', { name: 'Move to Left' })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('menuitem', { name: 'Move to Right' })).not.toHaveAttribute('aria-disabled');
    await userEvent.keyboard('{Escape}');
    await userEvent.click(screen.getByRole('button', { name: /Columns/ }));
    expect(await screen.findByRole('menuitemcheckbox', { name: 'Company' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitemcheckbox', { name: 'Server' })).not.toBeInTheDocument();
    // Only one column is held in place on a phone, so no other covers it.
    expect(cell.parentElement!.querySelectorAll('[class*="max-sm:sticky"]')).toHaveLength(1);
    expect(cell.className).toContain('max-sm:sticky');
  });

  it('shows the whole server text, on a second line when it is long', async () => {
    const server = '[fd00:1111:2222:3333:4444:5555:6666:7777]:1433';
    service.notListed.mockResolvedValue([{ ...MOCK_NOT_LISTED[0], server }]);
    render(<NotListedServers onAllowed={vi.fn()} />);
    const text = await screen.findByText(server);
    expect(text).toHaveClass('whitespace-normal', 'break-all');
    expect(text.className).not.toMatch(/truncate|line-clamp/);
  });

  it('on a phone leaves room between server and Allow, with the company under the server', async () => {
    const width = async (phone: boolean) => {
      const media = vi.spyOn(window, 'matchMedia').mockImplementation(
        (query) =>
          ({ matches: phone && query === '(max-width: 639px)', addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as MediaQueryList,
      );
      const { unmount } = render(<NotListedServers onAllowed={vi.fn()} />);
      const cell = (await screen.findByText(MOCK_NOT_LISTED[0].server)).closest('td')!;
      const heads = screen.getAllByRole('columnheader');
      const px = (el: HTMLElement) => parseInt(el.style.width, 10);
      const held = px(heads[0]) + px(heads[heads.length - 1]);
      const company = within(cell).queryByText('Example Trading HQ');
      unmount();
      media.mockRestore();
      return { held, company };
    };
    const phone = await width(true);
    expect(phone.company).not.toBeNull();
    // A 375 px screen gives the table 341 px.
    expect(341 - phone.held).toBeGreaterThanOrEqual(90);
    expect((await width(false)).company).toBeNull();
  });

  it('shows the whole connection name on a phone, on more lines when it is long', async () => {
    const connectionName = 'Example Trading northern region warehouse books 2026';
    service.notListed.mockResolvedValue([{ ...MOCK_NOT_LISTED[0], connectionName }]);
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(
      (query) =>
        ({ matches: query === '(max-width: 639px)', addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as MediaQueryList,
    );
    render(<NotListedServers onAllowed={vi.fn()} />);
    const text = await screen.findByText(connectionName);
    expect(text).toHaveClass('whitespace-normal', 'break-words');
    expect(text.className).not.toMatch(/truncate|line-clamp/);
    // Narrow enough for the room between Server and Allow, padding aside.
    const heads = screen.getAllByRole('columnheader');
    const px = (el: HTMLElement) => parseInt(el.style.width, 10);
    const connection = heads.find((h) => h.textContent?.includes('Connection'))!;
    expect(px(connection) - 16).toBeLessThanOrEqual(375 - 34 - px(heads[0]) - px(heads[heads.length - 1]) + 8);
    media.mockRestore();
  });

  it('keeps the row when Allow fails', async () => {
    service.allow.mockRejectedValue(new Error('No.'));
    const onAllowed = vi.fn();
    render(<NotListedServers onAllowed={onAllowed} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Allow 10.20.30.40:1433' }));
    expect(screen.getByText('Main books')).toBeInTheDocument();
    expect(onAllowed).not.toHaveBeenCalled();
  });

  it('offers no Allow without the right', async () => {
    can.mockReturnValue(false);
    render(<NotListedServers onAllowed={vi.fn()} />);
    expect(await screen.findByText('Main books')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Allow / })).not.toBeInTheDocument();
  });

  it('says so when nothing is left, and when it cannot load', async () => {
    service.notListed.mockResolvedValue([]);
    const { unmount } = render(<NotListedServers onAllowed={vi.fn()} />);
    expect(await screen.findByText(/Every saved connection is on the list/)).toBeInTheDocument();
    unmount();
    service.notListed.mockRejectedValue(new Error('down'));
    render(<NotListedServers onAllowed={vi.fn()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the connections.');
  });
});

describe('notListedPage', () => {
  it('puts the connections in use first, and searches, filters and sorts', () => {
    const names = (q: Partial<ListQuery>) =>
      notListedPage([...MOCK_NOT_LISTED].reverse(), { ...QUERY, ...q }).data.map((r) => r.connectionName);
    expect(names({})).toEqual(['Main books', 'Old books']);
    expect(names({ search: 'sql.example' })).toEqual(['Old books']);
    expect(names({ sort: { id: 'connection', desc: true } })).toEqual(['Old books', 'Main books']);
  });
});
