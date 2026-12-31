import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LeadDelivery, LeadFields, LeadSources, createKeyAdapter, type HostSourceKind, type LeadSource } from '../dist/index.js';
import { BASE, SOURCE, serviceFetch } from './helpers';

const manage = { view: true, manage: true };
const company = { id: 'c-1', name: 'Example' };

const ownForms = (create: HostSourceKind['create'], list?: HostSourceKind['list']): HostSourceKind => ({
  key: 'own_form',
  label: 'Own form',
  list: list ?? (async () => [{ id: '7', name: 'Counter form', status: 'LIVE', createdAt: '2026-11-02T00:00:00Z' }]),
  create,
});

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('LeadSources in a plain page', () => {
  it('lists the sources through the host route, with no key and no dashboard call', async () => {
    const { fetch, calls } = serviceFetch();
    const spy = vi.spyOn(globalThis, 'fetch');
    render(<LeadSources adapter={createKeyAdapter({ basePath: BASE, fetch })} company={company} access={manage} />);
    expect((await screen.findAllByText('Example Page')).length).toBeGreaterThan(0);
    expect(screen.getByRole('heading', { name: 'Sources' })).toBeInTheDocument();
    expect(calls.every((c) => c.url.startsWith(`${BASE}/`) && !c.headers.has('Authorization'))).toBe(true);
    expect(spy).not.toHaveBeenCalled();
    expect(screen.queryByText('Leads (7 days)')).not.toBeInTheDocument();
  });

  it('shows dates in the host language and zone, and day/month/year without a language', async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    const { rerender } = render(<LeadSources adapter={adapter} access={manage} timeZone="Asia/Kuala_Lumpur" />);
    expect(await screen.findByText('04/11/2026, 4:00 pm')).toBeInTheDocument();
    rerender(<LeadSources adapter={adapter} access={manage} timeZone="Asia/Kuala_Lumpur" language="de" />);
    expect(await screen.findByText('04.11.26, 16:00')).toBeInTheDocument();
  });

  it('reads again for another company, and never sends which one', async () => {
    const { fetch, calls } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch });
    const { rerender } = render(<LeadSources adapter={adapter} access={manage} company={company} />);
    await screen.findAllByText('Example Page');
    const before = calls.length;
    rerender(<LeadSources adapter={adapter} access={manage} company={{ id: 'c-2', name: 'Other' }} />);
    await waitFor(() => expect(calls.length).toBeGreaterThan(before));
    expect(calls.some((c) => /c-[12]/.test(c.url + JSON.stringify(c.body ?? '')))).toBe(false);
  });

  it('shows the whole of a name that does not fit, and stays up', async () => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(40);
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    render(<LeadSources adapter={adapter} access={manage} />);
    const [name] = await screen.findAllByText('Example Page');
    await userEvent.hover(name);
    expect((await screen.findByRole('tooltip', {}, { timeout: 2000 })).textContent).toBe('Example Page');
  });

  it("uses the host's words", async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    render(<LeadSources adapter={adapter} access={manage} messages={{ sourcesTitle: 'Sumber', create: 'Tambah' }} />);
    expect(await screen.findByRole('heading', { name: 'Sumber' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Tambah' })).toBeInTheDocument();
  });

  it('offers nothing to set up to a person who may only look, and nothing at all without access', async () => {
    const { fetch, calls } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch });
    const { unmount } = render(<LeadSources adapter={adapter} access={{ view: true, manage: false }} allowDisconnect />);
    await screen.findAllByText('Example Page');
    expect(screen.queryByRole('button', { name: 'Create' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /actions/i })).not.toBeInTheDocument();
    unmount();
    const before = calls.length;
    render(<LeadSources adapter={adapter} access={{ view: false, manage: false }} />);
    expect(screen.getByText("You don't have access to this page.")).toBeInTheDocument();
    expect(calls).toHaveLength(before);
  });

  it('opens the setup from Create in a popup with this page as the return address', async () => {
    const popup = { location: { href: '' }, close: vi.fn() };
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
    const { fetch, calls } = serviceFetch();
    render(<LeadSources adapter={createKeyAdapter({ basePath: BASE, fetch })} access={manage} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Create' }));
    await waitFor(() => expect(popup.location.href).toBe('https://setup.example.com/connect#s=once'));
    expect(calls.find((c) => c.url.endsWith('/connect-sessions'))?.body).toEqual({
      returnOrigin: window.location.origin,
      sourceId: null,
    });
  });

  it("lists the host's own kind and creates it in the host's own form", async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    const list = vi.fn(ownForms({ open: () => {} }).list);
    const kinds = [ownForms({ render: ({ done }) => <button onClick={done}>Save my form</button> }, list)];
    const { container } = render(<LeadSources adapter={adapter} access={manage} hostKinds={kinds} />);
    expect(await screen.findByText('Counter form')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    const choice = await screen.findByRole('dialog');
    expect(container.contains(choice)).toBe(true);
    fireEvent.click(within(choice).getByRole('button', { name: 'Own form' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Save my form' }));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  // The columns are 1310 px wide: unpinned, the "..." leaves a 1280 px screen.
  it('keeps the row menu at the right edge, however wide the columns are', async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    render(<LeadSources adapter={adapter} access={manage} allowDisconnect />);
    const menu = await screen.findByRole('button', { name: /actions/i });
    expect(menu.closest('td')).toHaveAttribute('data-pinned', 'right');
  });

  it('keeps the other sources when the host kind cannot load, and says so', async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    const kinds = [ownForms({ open: () => {} }, () => Promise.reject(new Error('down')))];
    render(<LeadSources adapter={adapter} access={manage} hostKinds={kinds} />);
    expect((await screen.findAllByText('Example Page')).length).toBeGreaterThan(0);
    expect(await screen.findByText('Could not load Own form.')).toBeInTheDocument();
  });

  describe('a Google Form while its channel is switched off', () => {
    const form = { ...SOURCE, platform: 'google_forms', name: 'Enquiry form', needsMapping: [] };
    const show = async (status: LeadSource['status'], channels?: string[]) => {
      const { fetch, calls } = serviceFetch([{ ...form, status }], undefined, channels);
      render(<LeadSources adapter={createKeyAdapter({ basePath: BASE, fetch })} access={manage} allowDisconnect />);
      await screen.findAllByText('Enquiry form');
      await userEvent.click(screen.getByRole('button', { name: /actions/i }));
      const items = (await screen.findAllByRole('menuitem')).map((i) => i.textContent);
      return { items, calls };
    };

    it('says so and offers only what the service accepts', async () => {
      expect((await show('LIVE', ['facebook', 'google'])).items).toEqual(['Disconnect']);
      expect(screen.getByText('Switched off')).toBeTruthy();
    });

    it('offers no reconnect either', async () => {
      expect((await show('NEEDS_RECONNECT', ['facebook'])).items).toEqual(['Disconnect']);
    });

    it.each([[['google_forms']], [undefined]])('is as usual when the channel is on or not known (%s)', async (channels) => {
      expect((await show('LIVE', channels)).items).toEqual(['Import earlier answers', 'Disconnect']);
      expect(screen.queryByText('Switched off')).toBeNull();
    });
  });

  describe('Disconnect', () => {
    async function startDisconnect() {
      const { fetch, calls } = serviceFetch();
      const adapter = createKeyAdapter({ basePath: BASE, fetch });
      const { container } = render(<LeadSources adapter={adapter} access={manage} allowDisconnect />);
      await screen.findAllByText('Example Page');
      await userEvent.click(screen.getByRole('button', { name: /actions/i }));
      const item = await screen.findByRole('menuitem', { name: 'Disconnect' });
      expect(container.contains(item)).toBe(true);
      vi.useFakeTimers({ shouldAdvanceTime: true });
      fireEvent.click(item);
      const cancel = await screen.findByRole('button', { name: /cancel/i });
      return { cancel, deleted: () => calls.filter((c) => c.method === 'DELETE').length };
    }

    it('waits for its countdown', async () => {
      const { deleted } = await startDisconnect();
      await act(() => vi.advanceTimersByTimeAsync(9_000));
      expect(deleted()).toBe(0);
      await act(() => vi.advanceTimersByTimeAsync(3_000));
      expect(deleted()).toBe(1);
    });

    it('never happens after Cancel', async () => {
      const { cancel, deleted } = await startDisconnect();
      fireEvent.click(cancel);
      await act(() => vi.advanceTimersByTimeAsync(15_000));
      expect(deleted()).toBe(0);
    });
  });
});

describe('LeadFields in a plain page', () => {
  it('edits the lead fields and lists the form maps', async () => {
    const { fetch, calls } = serviceFetch();
    render(<LeadFields adapter={createKeyAdapter({ basePath: BASE, fetch })} access={manage} />);
    expect(await screen.findByText('Brochure')).toBeInTheDocument();
    fireEvent.change(await screen.findByRole('textbox', { name: 'Label 1' }), { target: { value: 'Full name' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save fields' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT' && c.url === `${BASE}/fields`)).toBe(true));
  });

  it('leaves out the field list when the host publishes its fields itself', async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    render(<LeadFields adapter={adapter} access={manage} hideFieldList />);
    expect(await screen.findByText('Brochure')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save fields' })).not.toBeInTheDocument();
  });
});

describe('LeadDelivery in a plain page', () => {
  it('shows the leads address the host gave', async () => {
    const leadsUrl = 'https://service.example.com/api/v1/lead-capture/leads';
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch, leadsUrl });
    render(<LeadDelivery adapter={adapter} access={manage} />);
    expect(await screen.findByDisplayValue(leadsUrl)).toBeInTheDocument();
  });
});

describe('createKeyAdapter', () => {
  it("throws the service's own code and message", async () => {
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch().fetch });
    await expect(adapter.formQuestions('nope', '1')).rejects.toMatchObject({ status: 404, code: 'not_found', message: 'Nothing here.' });
  });

  it('pages, filters and sorts the list the service answers whole', async () => {
    const rows = ['a', 'b', 'c'].map((id) => ({ ...SOURCE, id, name: `Page ${id}`, status: id === 'b' ? ('DRAFT' as const) : SOURCE.status }));
    const adapter = createKeyAdapter({ basePath: BASE, fetch: serviceFetch(rows).fetch });
    const query = { pageSize: 1, sort: { id: 'name', desc: true }, statuses: ['LIVE'], platforms: [] };
    expect((await adapter.listSources({ ...query, page: 0 })).data[0].id).toBe('c');
    const second = await adapter.listSources({ ...query, page: 1 });
    expect([second.data[0].id, second.total]).toEqual(['a', 2]);
  });
});
