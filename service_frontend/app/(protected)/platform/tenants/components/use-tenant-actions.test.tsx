import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TenantListItem } from '@/types/tenant-admin';
import { useTenantActions } from './use-tenant-actions';

const push = vi.hoisted(() => vi.fn());
vi.mock('next/navigation', () => ({ useRouter: () => ({ push }) }));
vi.mock('next-auth/react', () => ({ useSession: () => ({ data: null }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/services/tenant-admin-service', () => ({
  tenantAdminService: {
    purge: vi.fn(async () => undefined),
    statusGraph: vi.fn(async () => ({
      entityType: 'tenant',
      statuses: [
        { id: 's-active', key: 'active', label: 'Active' },
        { id: 's-suspended', key: 'suspended', label: 'Suspended' },
        { id: 's-archived', key: 'archived', label: 'Archived', isArchived: true },
      ],
      transitions: [
        { id: 't-suspend', fromStatusId: 's-active', toStatusId: 's-suspended', label: 'Suspend', sortOrder: 1 },
        { id: 't-archive', fromStatusId: 's-active', toStatusId: 's-archived', label: 'Archive', sortOrder: 2 },
      ],
    })),
  },
}));

const tenant = { id: 'ten-1', name: 'Zzt One', slug: 'zzt-one', statusId: 's-active', isPlatform: false } as TenantListItem;

async function actions() {
  const { result } = renderHook(() => useTenantActions());
  await waitFor(() => expect(result.current.some((a) => a.label === 'Suspend')).toBe(true));
  return result.current;
}

describe('the menu on a tenant page (F267)', () => {
  beforeEach(() => push.mockClear());

  it('has every action the list has for one tenant, apart from Edit, which is a button there', async () => {
    const all = await actions();
    const row = all.filter((a) => a.surfaces.row && a.id !== 'edit').map((a) => a.label);
    expect(row).toEqual(expect.arrayContaining(['Suspend', 'Archive', 'Delete permanently']));
    expect(all.filter((a) => a.surfaces.form).map((a) => a.label)).toEqual(row);
  });

  it('goes back to the list after a permanent delete, and only refreshes when already there', async () => {
    const purge = (await actions()).find((a) => a.id === 'purge');
    const reload = vi.fn();
    await purge?.run?.([tenant], { reload, backHref: '/platform/tenants?ctx=1' });
    expect(push).toHaveBeenCalledWith('/platform/tenants?ctx=1');
    expect(reload).not.toHaveBeenCalled();
    await purge?.run?.([tenant], { reload });
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
