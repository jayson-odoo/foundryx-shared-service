import type { ReactElement } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Connection, IntegrationProvider } from '@/types/integration';
import { useConnectionForm } from './use-connection-form';

const { service } = vi.hoisted(() => ({ service: { providers: vi.fn(), get: vi.fn() } }));

vi.mock('@/services/integration-service', () => ({ integrationService: service }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/components/fx/pages/w4-templates/use-fx-actor', () => ({ useFxActor: () => 'x' }));
vi.mock('./use-connection-actions', () => ({ useConnectionActions: () => [] }));

const PROVIDER = {
  provider: 'autocount_sql_hosts',
  type: 'autocount_servers',
  title: 'AutoCount servers inside our network',
  fields: [
    { key: 'hosts', label: 'Allowed servers', type: 'textarea' },
    { key: 'refuse', label: 'Refuse', type: 'select', options: ['off', 'on'] },
  ],
} as unknown as IntegrationProvider;

const saved = (hosts: string): Connection =>
  ({
    id: 'list-1',
    provider: 'autocount_sql_hosts',
    type: 'autocount_servers',
    name: 'List',
    config: { hosts, refuse: 'off' },
    updatedAt: hosts,
  }) as unknown as Connection;

async function open() {
  service.providers.mockResolvedValue([PROVIDER]);
  service.get.mockResolvedValue(saved('relay'));
  const hook = renderHook(() => useConnectionForm('list-1', true));
  await waitFor(() => expect(hook.result.current.form.getValues('config.hosts')).toBe('relay'));
  const allow = async () => {
    service.get.mockResolvedValue(saved('relay\nsql.example.test:1433'));
    const tab = hook.result.current.config!.tabs.find((t) => t.id === 'not-listed')!;
    const element = tab.render({ editing: true } as never) as ReactElement<{
      onAllowed: (server: string) => void;
    }>;
    await act(async () => element.props.onAllowed('sql.example.test:1433'));
    await waitFor(() => expect(hook.result.current.form.getValues('config.hosts')).toContain('sql.example.test'));
  };
  return { form: () => hook.result.current.form, allow };
}

beforeEach(() => vi.clearAllMocks());

describe('Allow in the middle of an edit', () => {
  it('keeps the switch the person just turned on, and takes the saved list', async () => {
    const { form, allow } = await open();
    act(() => form().setValue('config.refuse', 'on', { shouldDirty: true }));
    await allow();
    expect(form().getValues('config')).toMatchObject({ hosts: 'relay\nsql.example.test:1433', refuse: 'on' });
  });

  it('adds the server to a list that is being typed', async () => {
    const { form, allow } = await open();
    act(() => form().setValue('config.hosts', 'relay\ntyped.example.test\n', { shouldDirty: true }));
    await allow();
    expect(form().getValues('config.hosts')).toBe('relay\ntyped.example.test\nsql.example.test:1433');
  });
});
