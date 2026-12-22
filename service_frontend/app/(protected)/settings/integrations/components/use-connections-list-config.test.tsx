import type { ReactNode } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Connection } from '@/types/integration';
import { FX_TYPE_LABELS, useConnectionsListConfig } from './use-connections-list-config';

const providers = vi.fn();
vi.mock('@/services/integration-service', () => ({
  integrationService: { providers: () => providers() },
}));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({ formatDate: String, formatDateTime: String }),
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
    expect(screen.getByText('Image registry')).toBeInTheDocument();
    expect(FX_TYPE_LABELS.image_registry).toBe('Image registry');
  });

  it('is a Type filter option where the workspace can connect it', async () => {
    expect(optionsOf(await configFor([SMTP, IMAGE]), 'type')).toContainEqual({
      label: 'Image registry',
      value: 'image_registry',
    });
  });

  it('is no Type filter option in a workspace that cannot connect it', async () => {
    const values = optionsOf(await configFor([SMTP]), 'type').map((o) => o.value);
    expect(values).toEqual(['email', 'storage', 'llm', 'erp']);
  });
});
