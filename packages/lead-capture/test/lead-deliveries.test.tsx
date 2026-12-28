import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { createKeyAdapter, LeadDeliveries, type DeliveredLead, type LeadCaptureAdapter } from '../dist/index.js';
import { BASE, LEAD, SOURCE, serviceFetch } from './helpers';

const manage = { view: true, manage: true };
const look = { view: true, manage: false };

function setUp(leads?: DeliveredLead[]) {
  const { fetch, calls } = serviceFetch([SOURCE], leads);
  const lists = () => calls.filter((c) => c.url.includes('/delivered-leads?'));
  return { adapter: createKeyAdapter({ basePath: BASE, fetch }), calls, lists, params: () => new URL(lists().at(-1)!.url, 'http://host').searchParams };
}

beforeEach(() => {
  window.localStorage.clear();
  window.history.replaceState(null, '', '/');
});

describe('LeadDeliveries in a plain page', () => {
  it('shows each lead with its source, delivery state, last try and reason', async () => {
    const { adapter, calls } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} timeZone="Asia/Kuala_Lumpur" />);
    // Looked up again on each try: the row is redrawn once the source names arrive.
    await waitFor(() => {
      const row = screen.getByText('lead@example.com').closest('tr')!;
      for (const text of ['15/11/2026, 1:12 pm', 'Facebook', 'Example Page', 'Brochure', 'Example Person', '+15550100001', 'Failed', '16/11/2026, 9:48 pm', 'The receiver answered 500.', 'No'])
        expect(within(row).getByText(text)).toBeInTheDocument();
    });
    expect(screen.getByRole('heading', { name: 'Delivered leads' })).toBeInTheDocument();
    expect(calls.every((c) => c.url.startsWith(`${BASE}/`) && !c.headers.has('Authorization'))).toBe(true);
  });

  it('asks the server for the page, newest first', async () => {
    const { adapter, params } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} company={{ id: 'c-1', name: 'Example' }} />);
    await screen.findByText('lead@example.com');
    expect(Object.fromEntries(params())).toMatchObject({ page: '0', sort: 'receivedAt', order: 'desc' });
    expect(params().toString()).not.toContain('c-1');
  });

  it('sorts Last sent and Reason on the server; the name, stored encrypted, does not sort', async () => {
    const { adapter, params, lists } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    for (const [title, sort] of [['Last sent', 'lastAttemptAt'], ['Reason', 'lastError']]) {
      await userEvent.click(within(await screen.findByRole('columnheader', { name: title })).getByText(title));
      await waitFor(() => expect(params().get('sort')).toBe(sort));
      await userEvent.keyboard('{Escape}'); // the title opens its menu too
    }
    await userEvent.click(within(await screen.findByRole('columnheader', { name: 'Name' })).getByText('Name'));
    expect(screen.queryByRole('menuitem', { name: /asc|desc/i })).toBeNull();
    expect(lists().filter((c) => c.url.includes('sort=name'))).toEqual([]);
  }, 20_000);

  it('keeps its sort after a reload of the page', async () => {
    const { adapter, params, lists } = setUp();
    const first = render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com'); // the titles wait for the first rows
    await userEvent.click(within(await screen.findByRole('columnheader', { name: 'Reason' })).getByText('Reason'));
    await waitFor(() => expect(params().get('sort')).toBe('lastError'));
    first.unmount();
    const before = lists().length;
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    expect(lists().length).toBeGreaterThan(before);
    expect(params().get('sort')).toBe('lastError');
  });

  it('keeps an open row menu when the source names arrive later', async () => {
    const { fetch } = serviceFetch([SOURCE], undefined);
    let release = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    const late: typeof fetch = async (input, init) => {
      if (String(input) === `${BASE}/sources`) await gate;
      return fetch(input, init);
    };
    render(<LeadDeliveries adapter={createKeyAdapter({ basePath: BASE, fetch: late })} access={manage} />);
    const cell = await screen.findByText('lead@example.com');
    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    await screen.findByRole('menuitem', { name: 'Send again' });
    release();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.getByRole('menuitem', { name: 'Send again' })).toBeInTheDocument();
    expect(cell).toBeInTheDocument();
  });

  it('opens on the sort the person left, also on a new visit', async () => {
    const { adapter, params } = setUp();
    const first = render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    await userEvent.click(within(screen.getByRole('columnheader', { name: 'Reason' })).getByText('Reason'));
    await waitFor(() => expect(params().get('sort')).toBe('lastError'));
    first.unmount();
    window.history.replaceState(null, '', '/another-visit'); // the address holds nothing
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    expect([params().get('sort'), params().get('order')]).toEqual(['lastError', 'asc']);
  });

  it('keeps what was searched out of the address and the browser storage', async () => {
    const { adapter, params } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    await userEvent.type(screen.getByPlaceholderText('Search leads'), 'ana@example.com');
    await waitFor(() => expect(params().get('search')).toBe('ana@example.com'));
    const ctx = new URLSearchParams(window.location.search).get('ctx') ?? '';
    const kept = window.atob(ctx.replace(/-/g, '+').replace(/_/g, '/'));
    expect(kept).toContain('"page"'); // the rest of the list state is still there
    expect(kept + JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage })).not.toContain('ana');
  });

  it('opens on the newest when what it remembered is of no use', async () => {
    window.localStorage.setItem('foundryx-lead-capture:lead-capture.delivered-leads:sort', '{"id":"secret"');
    const { adapter, params } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    expect([params().get('sort'), params().get('order')]).toEqual(['receivedAt', 'desc']);
  });

  it('gives touch sizes to the list and to the menus it opens', async () => {
    const { adapter } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('lead@example.com');
    let area: HTMLElement | null = screen.getAllByRole('table')[0];
    while (area && !area.className.includes('pointer-coarse:[&_button]:min-h-11')) area = area.parentElement;
    expect(area).not.toBeNull();
    // The package's styles reach only what is below its root (scripts/package-css.mjs).
    expect(area!.parentElement!.closest('.fx-lcp')).not.toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    expect(area).toContainElement(await screen.findByRole('menuitem', { name: 'Send again' }));
  });

  it('cancels a list request nobody waits for any more', async () => {
    const { fetch } = serviceFetch([SOURCE], undefined);
    const signals: (AbortSignal | null | undefined)[] = [];
    const watched: typeof fetch = (input, init) => {
      if (String(input).includes('/delivered-leads?')) signals.push(init?.signal);
      return fetch(input, init);
    };
    const page = render(<LeadDeliveries adapter={createKeyAdapter({ basePath: BASE, fetch: watched })} access={manage} />);
    await screen.findByText('lead@example.com');
    await userEvent.click(within(screen.getByRole('columnheader', { name: 'Reason' })).getByText('Reason'));
    await waitFor(() => expect(signals).toHaveLength(2));
    expect(signals.map((s) => s?.aborted)).toEqual([true, false]);
    page.unmount();
    expect(signals[1]?.aborted).toBe(true);
  });

  it('says a lead that never went out was not sent', async () => {
    const { adapter } = setUp([{ ...LEAD, deliveryStatus: 'NONE', lastAttemptAt: null, lastError: null }]);
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await waitFor(() => expect(screen.getByText('Not sent')).toBeInTheDocument());
  });

  it('says a lead that waits for its next try is retrying, and lets it go now', async () => {
    const { adapter } = setUp([{ ...LEAD, deliveryStatus: 'RETRYING' }]);
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await waitFor(() => expect(screen.getByText('Retrying')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: /actions/i })).toBeInTheDocument();
  });

  it('sends one lead again, says so and reads the list again', async () => {
    const { adapter, calls, lists } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('Failed');
    const before = lists().length;
    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Send again' }));
    expect(await screen.findByText('Lead sent again.')).toBeInTheDocument();
    expect(await screen.findByText('Sending')).toBeInTheDocument();
    expect(calls.filter((c) => c.method === 'POST').map((c) => c.url)).toEqual([`${BASE}/delivered-leads/lead-1/send-again`]);
    expect(lists().length).toBeGreaterThan(before);
  });

  it("shows the service's own words when it refuses", async () => {
    const { adapter } = setUp([{ ...LEAD, id: 'gone' }]);
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('Failed');
    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Send again' }));
    expect(await screen.findByText('Nothing here.')).toBeInTheDocument();
  });

  it('offers it only on a lead the service will send, and only to a person who may manage', async () => {
    const first = setUp([{ ...LEAD, canResend: false }]);
    const { unmount } = render(<LeadDeliveries adapter={first.adapter} access={manage} />);
    await screen.findByText('Failed');
    expect(screen.queryByRole('button', { name: /actions/i })).not.toBeInTheDocument();
    unmount();
    render(<LeadDeliveries adapter={setUp().adapter} access={look} />);
    await screen.findByText('Failed');
    expect(screen.queryByRole('button', { name: /actions/i })).not.toBeInTheDocument();
  });

  it('filters on the server, and reads the list once at the start', async () => {
    const { adapter, lists, params } = setUp();
    render(<LeadDeliveries adapter={adapter} access={manage} />);
    await screen.findByText('Failed');
    expect(lists()).toHaveLength(1);
    await userEvent.click(screen.getByRole('button', { name: /filter/i }));
    await userEvent.click(await screen.findByRole('combobox', { name: 'Filter field' }));
    for (const name of ['Channel', 'Delivery', 'Received', 'Test lead']) expect(await screen.findByRole('option', { name })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('option', { name: 'Test lead' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(params().get('isTest')).toBe('true'));
  });

  it('reads nothing for a person without access, and an adapter without the calls lists nothing', async () => {
    const { adapter, calls } = setUp();
    const { unmount } = render(<LeadDeliveries adapter={adapter} access={{ view: false, manage: false }} />);
    expect(screen.getByText("You don't have access to this page.")).toBeInTheDocument();
    expect(calls).toHaveLength(0);
    unmount();
    const own: LeadCaptureAdapter = { ...adapter, deliveredLeads: undefined };
    render(<LeadDeliveries adapter={own} access={manage} />);
    await waitFor(() => expect(screen.queryByText('lead@example.com')).not.toBeInTheDocument());
  });
});

describe('createKeyAdapter delivered leads', () => {
  it('sends every filter by the name the service knows', async () => {
    const { adapter, params } = setUp();
    await adapter.deliveredLeads!.list({
      page: 2,
      pageSize: 50,
      search: 'a&b',
      sort: { id: 'deliveryStatus', desc: false },
      platforms: ['facebook', 'google'],
      sourceIds: ['src-1'],
      statuses: ['FAILED', 'NONE'],
      isTest: false,
      receivedFrom: '2026-11-01T00:00:00.000Z',
      receivedTo: '2026-11-30T23:59:59.999Z',
    });
    expect([...params()]).toEqual([
      ['page', '2'],
      ['pageSize', '50'],
      ['search', 'a&b'],
      ['sort', 'deliveryStatus'],
      ['order', 'asc'],
      ['platform', 'facebook'],
      ['platform', 'google'],
      ['sourceIds', 'src-1'],
      ['status', 'FAILED'],
      ['status', 'NONE'],
      ['isTest', 'false'],
      ['receivedFrom', '2026-11-01T00:00:00.000Z'],
      ['receivedTo', '2026-11-30T23:59:59.999Z'],
    ]);
  });
});
