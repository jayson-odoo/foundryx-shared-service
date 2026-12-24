import type { ReactNode } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Connection } from '@/types/integration';
import { connectionTypeLabel } from './connection-types';
import { useConnectionsListConfig } from './use-connections-list-config';

const providers = vi.fn();
const exportCsv = vi.fn();
vi.mock('@/services/integration-service', () => ({
  integrationService: { providers: () => providers(), exportCsv: (...args: unknown[]) => exportCsv(...args) },
}));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({ formatDate: String, formatDateTime: String, timeZone: 'Asia/Kuala_Lumpur' }),
}));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can: () => true }) }));
vi.mock('./use-connection-actions', () => {
  const actions: unknown[] = [];
  return { useConnectionActions: () => actions };
});

const SMTP = { provider: 'smtp', type: 'email', title: 'SMTP' };
const IMAGE = { provider: 'studio_image_registry', type: 'image_registry', title: 'Designer image' };

const optionsOf = (config: ReturnType<typeof useConnectionsListConfig>, field: string) =>
  config.filterFields?.find((f) => f.field === field)?.options ?? [];

async function configFor(catalogue: { provider: string }[]) {
  providers.mockResolvedValue(catalogue);
  const { result } = renderHook(() => useConnectionsListConfig());
  await waitFor(() => expect(optionsOf(result.current, 'provider')).toHaveLength(catalogue.length));
  return result.current;
}

describe('useConnectionsListConfig - the designer image connection type', () => {
  beforeEach(() => providers.mockReset());

  it('shows its plain name in the Type column and on the cards', async () => {
    const config = await configFor([SMTP, IMAGE]);
    const column = config.columns.find((c) => c.id === 'type') as ColumnDef<Connection>;
    const cell = column.cell as (ctx: { row: { original: Partial<Connection> } }) => ReactNode;
    render(<>{cell({ row: { original: { type: 'image_registry' } } })}</>);
    expect(screen.getByText('App image')).toBeInTheDocument();
    expect(connectionTypeLabel('image_registry')).toBe('App image');
  });

  it('is a Type filter option where the workspace can connect it', async () => {
    expect(optionsOf(await configFor([SMTP, IMAGE]), 'type')).toContainEqual({
      label: 'App image',
      value: 'image_registry',
    });
  });

  it('is no Type filter option in a workspace that cannot connect it', async () => {
    const values = optionsOf(await configFor([SMTP]), 'type').map((o) => o.value);
    expect(values).toEqual(['email']);
  });

  it('every type the workspace can connect is a Type filter option, once and in words (F1009)', async () => {
    const more = [
      { provider: 'stripe', type: 'payment', title: 'Stripe' },
      { provider: 'billplz', type: 'payment', title: 'Billplz' },
      { provider: 'google', type: 'calendar', title: 'Google Calendar' },
      { provider: 'github', type: 'scm', title: 'GitHub' },
      { provider: 'later', type: 'brand_new', title: 'Later' },
    ];
    expect(optionsOf(await configFor([SMTP, ...more]), 'type')).toEqual([
      { label: 'Brand new', value: 'brand_new' },
      { label: 'Calendar', value: 'calendar' },
      { label: 'Email', value: 'email' },
      { label: 'Payment', value: 'payment' },
      { label: 'Source control', value: 'scm' },
    ]);
  });

  it('asks for the file in the time zone the list shows', async () => {
    const config = await configFor([SMTP]);
    const query = { page: 0, pageSize: 25 } as never;
    config.exporter?.(query, ['created'], undefined);
    expect(exportCsv).toHaveBeenCalledWith(query, ['created'], undefined, 'Asia/Kuala_Lumpur');
  });
});
