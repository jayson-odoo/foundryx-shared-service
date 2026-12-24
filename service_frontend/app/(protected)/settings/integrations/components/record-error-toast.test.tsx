import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from '@/lib/toast';
import { Toaster } from '@/components/ui/sonner';
import type { NotListedServer } from '@/types/autocount-sql-host';
import type { Connection, IntegrationProvider } from '@/types/integration';
import { useConnectionForm } from './use-connection-form';
import { useNotListedServers } from './use-not-listed-servers';

/** The id every error about the open record is shown under. */
const RECORD_ERROR_TOAST = { id: 'record-error' };

/** An error of this record goes away once a later action on it works. The real
 *  toast is used: a mock would not show what stays on the screen. */
const { hosts, integrations } = vi.hoisted(() => ({
  hosts: { notListed: vi.fn(), allow: vi.fn() },
  integrations: { providers: vi.fn(), get: vi.fn(), update: vi.fn() },
}));

vi.mock('@/services/autocount-sql-host-service', () => ({ autocountSqlHostService: hosts }));
vi.mock('@/services/integration-service', () => ({ integrationService: integrations }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/components/fx/pages/w4-templates/use-fx-actor', () => ({ useFxActor: () => 'x' }));
vi.mock('./use-connection-actions', () => ({ useConnectionActions: () => [] }));

const ROW = { connectionId: 'c1', server: 'sql.example.test:1433' } as NotListedServer;
const PROVIDER = {
  provider: 'autocount_sql_hosts',
  type: 'autocount_servers',
  title: 'AutoCount servers',
  fields: [{ key: 'hosts', label: 'Allowed servers', type: 'textarea' }],
} as unknown as IntegrationProvider;
const SAVED = {
  id: 'list-1',
  provider: 'autocount_sql_hosts',
  type: 'autocount_servers',
  name: 'List',
  config: { hosts: 'relay' },
} as unknown as Connection;

beforeEach(() => {
  toast.dismiss();
  hosts.notListed.mockResolvedValue([ROW]);
  integrations.providers.mockResolvedValue([PROVIDER]);
  integrations.get.mockResolvedValue(SAVED);
  render(<Toaster />);
});

async function openForm() {
  const hook = renderHook(() => useConnectionForm('list-1', true));
  await waitFor(() => expect(hook.result.current.form.getValues('config.hosts')).toBe('relay'));
  return () => act(async () => void (await hook.result.current.config!.onSave!()));
}

describe('an error about this connection', () => {
  it('goes away when a later Allow works', async () => {
    const { result } = renderHook(() => useNotListedServers(vi.fn()));
    hosts.allow.mockRejectedValueOnce(new Error('The server was changed.'));
    await act(async () => result.current.allow(ROW));
    expect(await screen.findByText('The server was changed.')).toBeInTheDocument();
    hosts.allow.mockResolvedValueOnce(undefined);
    await act(async () => result.current.allow(ROW));
    expect(await screen.findByText(`${ROW.server} is on the list.`)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('The server was changed.')).not.toBeInTheDocument());
  });

  it('goes away when a later save works', async () => {
    const save = await openForm();
    integrations.update.mockRejectedValueOnce(new Error('Not saved.'));
    await save();
    expect(await screen.findByText('Not saved.')).toBeInTheDocument();
    integrations.update.mockResolvedValueOnce(SAVED);
    await save();
    expect(await screen.findByText('Connection saved.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('Not saved.')).not.toBeInTheDocument());
  });

  it('stays while nothing has worked since, and other errors stay too', async () => {
    const save = await openForm();
    act(() => void toast.error('Another screen failed.'));
    act(() => void toast.error('Turn off refusing first.', RECORD_ERROR_TOAST));
    expect(await screen.findByText('Turn off refusing first.')).toBeInTheDocument();
    integrations.update.mockResolvedValueOnce(SAVED);
    await save();
    await waitFor(() => expect(screen.queryByText('Turn off refusing first.')).not.toBeInTheDocument());
    expect(screen.getByText('Another screen failed.')).toBeInTheDocument();
  });
});
