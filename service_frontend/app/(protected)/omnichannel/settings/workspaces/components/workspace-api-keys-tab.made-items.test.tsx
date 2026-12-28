/**
 * #527: revoking a key lists, by name, the webhooks and automations made with
 * it. "Also switch them off" is ticked; items without a recorded key are listed
 * apart as "Unknown key", unticked. A key with none parks straight away.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from '@/lib/toast';
import { RevokeApiKeyDialog } from './revoke-api-key-dialog';
import { ApiKeysTab } from './workspace-api-keys-tab';

const madeItems = vi.fn();
const park = vi.fn();
const fx = vi.hoisted(() => ({ on: false }));

vi.mock('@/hooks/use-fx', async (orig) => ({
  ...(await orig<typeof import('@/hooks/use-fx')>()),
  useFx: () => fx.on,
  useFxSetting: (id: string) => (id === 'hold' ? false : undefined),
}));

vi.mock('@/services/api-keys-service', () => ({
  apiKeysService: {
    list: vi.fn().mockResolvedValue([
      ['key-1', 'Order sync'],
      ['key-2', 'Reports'],
    ].map(([id, name]) => ({
      id,
      workspaceId: 'wsp-001',
      name,
      keyPrefix: 'abcdefgh',
      maskedKey: 'fxw_live_abcdefgh....',
      status: 'ACTIVE',
      lastUsedAt: null,
      revokedAt: null,
      createdAt: '2026-07-04T00:00:00Z',
      webhookEndpointCount: 0,
    }))),
    madeItems: (...a: unknown[]) => madeItems(...a),
    mint: vi.fn(),
    revoke: vi.fn(),
  },
}));

vi.mock('@/services/pending-actions-service', () => ({
  pendingActionsService: {
    park: (...a: unknown[]) => park(...a),
    cancel: vi.fn(),
    current: vi.fn().mockResolvedValue({ pending: null }),
  },
}));

vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({ can: () => true, ready: true, permissions: new Set<string>() }),
}));

vi.mock('@/lib/toast', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), dismiss: vi.fn() },
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
  getSession: vi.fn().mockResolvedValue(null),
  signOut: vi.fn(),
}));

vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({ formatDate: () => 'Jul', formatDateTime: () => 'Jul' }),
}));

const NONE = {
  outgoingWebhooks: [],
  incomingWebhooks: [],
  automations: [],
  unknownKey: { outgoingWebhooks: [], incomingWebhooks: [] },
};
const MADE = {
  ...NONE,
  outgoingWebhooks: [{ id: 'e1', name: 'Orders out', isOn: true }],
  incomingWebhooks: [{ id: 'h1', name: 'Website form', isOn: true }],
  automations: [{ id: 'a1', name: 'Welcome reply', isOn: true }],
};
const UNKNOWN = {
  ...MADE,
  unknownKey: {
    outgoingWebhooks: [],
    incomingWebhooks: [{ id: 'h2', name: 'Older form', isOn: true }],
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  fx.on = false;
  park.mockResolvedValue({
    id: 'pa-1',
    status: 'pending',
    commitAt: new Date(Date.now() + 10_000).toISOString(),
    windowSeconds: 10,
  });
});

async function clickRevoke() {
  render(<ApiKeysTab workspaceId="wsp-001" creating={false} />);
  await clickRevokeOf('Order sync');
}

async function clickRevokeOf(name: string) {
  // The Foundryx look also draws a card with the same name: take the table row.
  const row = (await screen.findAllByText(name))
    .map((el) => el.closest('tr'))
    .find((tr) => tr !== null) as HTMLElement;
  await userEvent.click(within(row).getByRole('button', { name: /actions/i }));
  await userEvent.click(await screen.findByRole('menuitem', { name: 'Revoke' }));
}

async function confirm(dialog: HTMLElement) {
  await userEvent.click(within(dialog).getByRole('button', { name: /^revoke/i }));
  await waitFor(() => expect(park).toHaveBeenCalledTimes(1));
  return park.mock.calls[0][3];
}

describe('#527 items made with the key, on revoke', () => {
  it.each([
    ['dialog', false],
    ['alertdialog', true],
  ])('lists every item by name with switch off ticked (%s)', async (role, on) => {
    fx.on = on;
    madeItems.mockResolvedValue(MADE);
    await clickRevoke();
    const dialog = await screen.findByRole(role);
    for (const name of ['Orders out', 'Website form', 'Welcome reply']) {
      expect(within(dialog).getByText(name)).toBeInTheDocument();
    }
    expect(within(dialog).getByLabelText(/switch them off/i)).toBeChecked();
    expect(within(dialog).queryByText(/unknown key/i)).not.toBeInTheDocument();
    const sent = await confirm(dialog);
    expect(sent).toMatchObject({ switchOff: true });
    expect(sent).not.toHaveProperty('switchOffUnknown');
  });

  it('keeps them when the tick is removed', async () => {
    madeItems.mockResolvedValue(MADE);
    await clickRevoke();
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByLabelText(/switch them off/i));
    expect(await confirm(dialog)).toMatchObject({ switchOff: false });
  });

  it('names items without a recorded key "Unknown key", not ticked', async () => {
    madeItems.mockResolvedValue(UNKNOWN);
    await clickRevoke();
    const dialog = await screen.findByRole('dialog');
    const unknown = within(dialog).getByRole('group', { name: /unknown key/i });
    expect(within(unknown).getByText('Older form')).toBeInTheDocument();
    const tick = within(unknown).getByRole('checkbox');
    expect(tick).not.toBeChecked();
    await userEvent.click(tick);
    expect(await confirm(dialog)).toMatchObject({ switchOff: true, switchOffUnknown: true });
  });

  it('a key with none still shows the "Unknown key" items', async () => {
    madeItems.mockResolvedValue({ ...NONE, unknownKey: UNKNOWN.unknownKey });
    await clickRevoke();
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Older form')).toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox')).not.toBeChecked();
    expect(park).not.toHaveBeenCalled();
  });

  it('a key with none shows no list and parks straight away', async () => {
    madeItems.mockResolvedValue(NONE);
    await clickRevoke();
    await waitFor(() => expect(park).toHaveBeenCalledTimes(1));
    expect(madeItems).toHaveBeenCalledWith('wsp-001', 'key-1');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('shows items already off as Off, without a tick when none is on', async () => {
    madeItems.mockResolvedValue({
      ...NONE,
      automations: [{ id: 'a1', name: 'Draft reply', isOn: false }],
    });
    await clickRevoke();
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Draft reply')).toBeInTheDocument();
    expect(within(dialog).getByText('Off')).toBeInTheDocument();
    expect(within(dialog).queryByRole('checkbox')).not.toBeInTheDocument();
    const sent = await confirm(dialog);
    for (const name of ['switchOff', 'pauseEndpoints', 'switchOffUnknown']) {
      expect(sent).not.toHaveProperty(name);
    }
  });

  it('sends only the unknown key choice when only its tick was shown', async () => {
    madeItems.mockResolvedValue({ ...NONE, unknownKey: UNKNOWN.unknownKey });
    await clickRevoke();
    const sent = await confirm(await screen.findByRole('dialog'));
    expect(sent).toMatchObject({ switchOffUnknown: false });
    expect(sent).not.toHaveProperty('switchOff');
  });

  it.each(['a list', 'nothing', 'an error'])(
    'shows the key clicked last when the first answer comes later with %s',
    async (late) => {
      let answer = () => {};
      madeItems.mockImplementation((_ws: string, id: string) =>
        id === 'key-2'
          ? Promise.resolve(MADE)
          : new Promise((resolve, reject) => {
              answer = () => {
                if (late === 'an error') reject(new Error('offline'));
                else resolve(late === 'nothing' ? NONE : UNKNOWN);
              };
            }),
      );
      await clickRevoke();
      await clickRevokeOf('Reports');
      const dialog = await screen.findByRole('dialog', { name: /revoke reports/i });
      await act(async () => answer());
      expect(screen.getByRole('dialog')).toBe(dialog);
      expect(dialog).toHaveAccessibleName(/revoke reports/i);
      expect(toast.error).not.toHaveBeenCalled();
      expect(park).not.toHaveBeenCalled();
      await confirm(dialog);
      expect(park.mock.calls[0]).toContain('key-2');
    },
  );

  it.each([
    ['dialog', false],
    ['alertdialog', true],
  ])('starts with fresh ticks for another key (%s)', async (role, on) => {
    fx.on = on;
    const props = { items: UNKNOWN, onConfirm: vi.fn(), onCancel: vi.fn() };
    const { rerender } = render(<RevokeApiKeyDialog keyId="key-1" keyName="Same" {...props} />);
    const ticks = () => within(screen.getByRole(role)).getAllByRole('checkbox');
    await userEvent.click(ticks()[0]);
    await userEvent.click(ticks()[1]);
    expect(ticks()[0]).not.toBeChecked();
    expect(ticks()[1]).toBeChecked();
    rerender(<RevokeApiKeyDialog keyId="key-2" keyName="Same" {...props} />);
    expect(ticks()[0]).toBeChecked();
    expect(ticks()[1]).not.toBeChecked();
  });

  it('says so and does not revoke when the items cannot be loaded', async () => {
    madeItems.mockRejectedValue(new Error('offline'));
    await clickRevoke();
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(park).not.toHaveBeenCalled();
  });
});
