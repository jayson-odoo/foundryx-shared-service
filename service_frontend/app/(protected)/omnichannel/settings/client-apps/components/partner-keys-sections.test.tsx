/**
 * Partner keys on the Client apps page (issue 357 section 1): one section per
 * client app - list, create (full key shown once), edit allowed return origins
 * and revoke with confirmation, over the existing partner-key routes.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ClientApp, PartnerKey } from '@/types/omnichannel';
import { PartnerKeysSections } from './partner-keys-sections';

const list = vi.fn();
const mint = vi.fn();
const setReturnOrigins = vi.fn();
const revoke = vi.fn();
const allowed = vi.fn();
const toastError = vi.fn();

vi.mock('@/services/partner-keys-service', () => ({
  partnerKeysService: {
    list: (...a: unknown[]) => list(...a),
    mint: (...a: unknown[]) => mint(...a),
    setReturnOrigins: (...a: unknown[]) => setReturnOrigins(...a),
    revoke: (...a: unknown[]) => revoke(...a),
  },
}));

vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({
    can: (p: string) => allowed(p),
    ready: true,
    permissions: new Set<string>(),
  }),
}));

vi.mock('@/lib/toast', () => ({
  toast: {
    success: vi.fn(),
    error: (...a: unknown[]) => toastError(...a),
    info: vi.fn(),
    dismiss: vi.fn(),
  },
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { permissions: [] } },
    status: 'authenticated',
  }),
  getSession: vi.fn().mockResolvedValue(null),
  signOut: vi.fn(),
}));

vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({
    formatDate: () => '1 Nov 2026',
    formatDateTime: () => '25 Nov 2026, 10:00',
    timeZone: 'UTC',
  }),
}));

const FULL_KEY = 'fxp_live_abcd1234thisisthesecrettail';

function app(id: string, name: string): ClientApp {
  return {
    id,
    name,
    slug: null,
    status: 'ACTIVE',
    isDefault: false,
    workspaceCount: 0,
    workspaces: [],
  };
}

const APPS = [app('app-general', 'General'), app('app-ecohub', 'Ecohub')];

function key(over: Partial<PartnerKey>): PartnerKey {
  return {
    id: 'pk-x',
    name: 'Key',
    keyPrefix: 'abcd1234',
    maskedKey: 'fxp_live_abcd1234••••',
    status: 'ACTIVE',
    allowedReturnOrigins: [],
    lastUsedAt: null,
    revokedAt: null,
    createdAt: '2026-11-01T00:00:00Z',
    clientAppId: 'app-ecohub',
    clientAppName: 'Ecohub',
    ...over,
  };
}

const PROD = key({
  id: 'pk-prod',
  name: 'Production',
  allowedReturnOrigins: ['https://crm.acme.com'],
  lastUsedAt: '2026-11-25T02:00:00Z',
});
const OLD = key({
  id: 'pk-old',
  name: 'Old staging',
  keyPrefix: 'zzzz9999',
  maskedKey: 'fxp_live_zzzz9999••••',
  status: 'REVOKED',
  revokedAt: '2026-11-02T00:00:00Z',
});
const GENERAL = key({
  id: 'pk-general',
  name: 'Back office',
  clientAppId: 'app-general',
  clientAppName: 'General',
});

beforeEach(() => {
  vi.clearAllMocks();
  allowed.mockReturnValue(true);
  list.mockResolvedValue([PROD, OLD, GENERAL]);
  mint.mockResolvedValue({
    key: key({ id: 'pk-new', name: 'New server' }),
    fullKey: FULL_KEY,
  });
  setReturnOrigins.mockResolvedValue(PROD);
  revoke.mockResolvedValue({ ...PROD, status: 'REVOKED' });
});

async function section(appName: string): Promise<HTMLElement> {
  return screen.findByRole('region', { name: `${appName} partner keys` });
}

async function rowFor(appName: string, keyName: string): Promise<HTMLElement> {
  const cell = await within(await section(appName)).findByText(keyName);
  const tr = cell.closest('tr');
  if (!tr) throw new Error(`no table row for ${keyName}`);
  return tr as HTMLElement;
}

async function rowAction(appName: string, keyName: string, action: string) {
  const tr = await rowFor(appName, keyName);
  await userEvent.click(within(tr).getByRole('button', { name: /actions/i }));
  await userEvent.click(await screen.findByRole('menuitem', { name: action }));
}

async function openCreate(appName: string): Promise<HTMLElement> {
  const region = await section(appName);
  await userEvent.click(
    within(region).getByRole('button', { name: 'Create partner key' }),
  );
  return screen.findByRole('dialog');
}

async function addOrigin(dialog: HTMLElement, origin: string) {
  const input = within(dialog).getByLabelText('New allowed origin');
  await userEvent.clear(input);
  await userEvent.type(input, origin);
  await userEvent.click(within(dialog).getByRole('button', { name: 'Add' }));
}

describe('partner keys: gate', () => {
  it('renders nothing and calls no route without partner_keys.manage', () => {
    allowed.mockImplementation((p: string) => p !== 'partner_keys.manage');
    const { container } = render(<PartnerKeysSections apps={APPS} />);
    expect(container).toBeEmptyDOMElement();
    expect(list).not.toHaveBeenCalled();
  });
});

describe('partner keys: list', () => {
  it('shows one section per client app holding only that app keys', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowFor('Ecohub', 'Production');
    const general = await section('General');
    expect(within(general).getByText('Back office')).toBeInTheDocument();
    expect(within(general).queryByText('Production')).not.toBeInTheDocument();
    expect(
      within(await section('Ecohub')).queryByText('Back office'),
    ).not.toBeInTheDocument();
    expect(list).toHaveBeenCalledTimes(1);
  });

  it('keeps the row menu at the right edge of the list', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    const row = within(await rowFor('Ecohub', 'Production'));
    expect(row.getByRole('button', { name: /actions/i }).closest('td')).toHaveAttribute('data-pinned', 'right');
  });

  it('a row shows name, masked key, client app, status, origins and last used', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    const row = within(await rowFor('Ecohub', 'Production'));
    expect(row.getByText('fxp_live_abcd1234••••')).toBeInTheDocument();
    expect(row.getByText('Ecohub')).toBeInTheDocument();
    expect(row.getByText('Active')).toBeInTheDocument();
    expect(row.getAllByText('https://crm.acme.com').length).toBeGreaterThan(0);
    expect(row.getByText('25 Nov 2026, 10:00')).toBeInTheDocument();
    const old = within(await rowFor('Ecohub', 'Old staging'));
    expect(old.getByText('Revoked')).toBeInTheDocument();
    expect(old.getByText('Never')).toBeInTheDocument();
  });

  it('offers no Trashed view: partner keys are revoked, never trashed', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowFor('Ecohub', 'Production');
    expect(screen.queryByText('Trashed')).not.toBeInTheDocument();
  });

  it('a revoked key offers no row action', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    const tr = await rowFor('Ecohub', 'Old staging');
    expect(
      within(tr).queryByRole('button', { name: /actions/i }),
    ).not.toBeInTheDocument();
  });

  it('shows the load error and no sections when the list fails', async () => {
    list.mockRejectedValue(new Error('Could not reach the server.'));
    render(<PartnerKeysSections apps={APPS} />);
    expect(
      await screen.findByText('Could not reach the server.'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('region')).not.toBeInTheDocument();
  });
});

describe('partner keys: create shows the key once', () => {
  it('preselects the section client app and mints with name, app and origins', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    const dialog = await openCreate('Ecohub');
    expect(
      within(dialog).getByRole('combobox', { name: 'Client app' }),
    ).toHaveTextContent('Ecohub');
    const submit = within(dialog).getByRole('button', { name: 'Create key' });
    expect(submit).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('Name'), ' New server ');
    await addOrigin(dialog, 'https://app.ecohub.com');
    await userEvent.click(submit);
    await waitFor(() =>
      expect(mint).toHaveBeenCalledWith({
        name: 'New server',
        clientAppId: 'app-ecohub',
        allowedReturnOrigins: ['https://app.ecohub.com'],
      }),
    );
  });

  it('mints for another client app chosen in the picker', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    const dialog = await openCreate('Ecohub');
    await userEvent.click(
      within(dialog).getByRole('combobox', { name: 'Client app' }),
    );
    await userEvent.click(
      await screen.findByRole('option', { name: 'General' }),
    );
    await userEvent.type(within(dialog).getByLabelText('Name'), 'Other');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Create key' }),
    );
    await waitFor(() =>
      expect(mint).toHaveBeenCalledWith({
        name: 'Other',
        clientAppId: 'app-general',
        allowedReturnOrigins: [],
      }),
    );
  });

  it('shows the full key with copy and says it is the key, not the id; Done drops it', async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    render(<PartnerKeysSections apps={APPS} />);
    const dialog = await openCreate('Ecohub');
    await user.type(within(dialog).getByLabelText('Name'), 'New server');
    await user.click(
      within(dialog).getByRole('button', { name: 'Create key' }),
    );
    expect(await within(dialog).findByLabelText('Partner key')).toHaveValue(
      FULL_KEY,
    );
    expect(
      within(dialog).getByText('This is the key, not the key id'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(/won.t be shown again/i),
    ).toBeInTheDocument();
    expect(dialog).not.toHaveTextContent('pk-new');
    await user.click(
      within(dialog).getByRole('button', { name: 'Copy partner key' }),
    );
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(FULL_KEY));
    // the list is reloaded behind the dialog, and the key stays on screen
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));

    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    expect(screen.queryByDisplayValue(FULL_KEY)).not.toBeInTheDocument();
    const again = await openCreate('Ecohub');
    expect(within(again).getByLabelText('Name')).toHaveValue('');
    expect(screen.queryByDisplayValue(FULL_KEY)).not.toBeInTheDocument();
  });

  it('will not create while a typed origin has not been added', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    const dialog = await openCreate('Ecohub');
    await userEvent.type(within(dialog).getByLabelText('Name'), 'New server');
    await userEvent.type(
      within(dialog).getByLabelText('New allowed origin'),
      'https://app.ecohub.com',
    );
    expect(
      within(dialog).getByRole('button', { name: 'Create key' }),
    ).toBeDisabled();
    expect(mint).not.toHaveBeenCalled();
  });

  it('keeps the form and shows the server reason when minting fails', async () => {
    mint.mockRejectedValue(new Error('Unknown client app.'));
    render(<PartnerKeysSections apps={APPS} />);
    const dialog = await openCreate('Ecohub');
    await userEvent.type(within(dialog).getByLabelText('Name'), 'New server');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Create key' }),
    );
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('Unknown client app.'),
    );
    expect(within(dialog).getByLabelText('Name')).toHaveValue('New server');
  });
});

describe('partner keys: edit allowed return origins', () => {
  it.each([
    'http://crm.acme.com',
    'https://crm.acme.com/path',
    'https://crm.acme.com/',
    'https://*.acme.com',
    'ftp://crm.acme.com',
    'https://user:pw@crm.acme.com',
    'crm.acme.com',
  ])('refuses %s and saves nothing new', async (bad) => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Edit origins');
    const dialog = await screen.findByRole('dialog');
    await addOrigin(dialog, bad);
    expect(within(dialog).getByRole('alert')).toBeInTheDocument();
    expect(
      within(dialog).queryByRole('button', { name: `Remove ${bad}` }),
    ).not.toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', { name: 'Save changes' }),
    ).toBeDisabled();
    expect(setReturnOrigins).not.toHaveBeenCalled();
  });

  it('accepts https with a port and http://localhost, then saves the whole list', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Edit origins');
    const dialog = await screen.findByRole('dialog');
    await addOrigin(dialog, 'https://staging.acme.com:8443');
    await addOrigin(dialog, 'http://localhost:3000');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Save changes' }),
    );
    await waitFor(() =>
      expect(setReturnOrigins).toHaveBeenCalledWith('pk-prod', [
        'https://crm.acme.com',
        'https://staging.acme.com:8443',
        'http://localhost:3000',
      ]),
    );
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  it('can remove every origin', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Edit origins');
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(
      within(dialog).getByRole('button', {
        name: 'Remove https://crm.acme.com',
      }),
    );
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Save changes' }),
    );
    await waitFor(() =>
      expect(setReturnOrigins).toHaveBeenCalledWith('pk-prod', []),
    );
  });

  it('stays open and shows the server reason when saving fails', async () => {
    setReturnOrigins.mockRejectedValue(new Error('Partner key not found.'));
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Edit origins');
    const dialog = await screen.findByRole('dialog');
    await addOrigin(dialog, 'https://b.acme.com');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Save changes' }),
    );
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('Partner key not found.'),
    );
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });
});

describe('partner keys: revoke with confirmation', () => {
  it('asks first, and Keep/Cancel revokes nothing', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Revoke');
    const confirm = await screen.findByRole('alertdialog');
    expect(confirm).toHaveTextContent('Production');
    expect(revoke).not.toHaveBeenCalled();
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Cancel' }),
    );
    await waitFor(() =>
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument(),
    );
    expect(revoke).not.toHaveBeenCalled();
  });

  it('revokes that key once confirmed and reloads the list', async () => {
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Revoke');
    const confirm = await screen.findByRole('alertdialog');
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Revoke' }),
    );
    await waitFor(() => expect(revoke).toHaveBeenCalledWith('pk-prod'));
    expect(revoke).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  it('shows the server reason when revoking fails', async () => {
    revoke.mockRejectedValue(new Error('Partner key not found.'));
    render(<PartnerKeysSections apps={APPS} />);
    await rowAction('Ecohub', 'Production', 'Revoke');
    const confirm = await screen.findByRole('alertdialog');
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Revoke' }),
    );
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('Partner key not found.'),
    );
  });
});
