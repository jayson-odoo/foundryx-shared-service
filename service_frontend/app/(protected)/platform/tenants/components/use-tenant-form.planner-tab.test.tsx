import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { TenantDetail } from '@/types/tenant-admin';
import type { StoreModule } from '@/types/app-store';
import { useTenantForm } from './use-tenant-form';

let permissions: string[] = [];
vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() })),
  useSearchParams: vi.fn(() => new URLSearchParams()),
  usePathname: vi.fn(() => '/platform/tenants/t1'),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { name: 'Operator', permissions } },
    status: 'authenticated',
  }),
}));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('./use-tenant-actions', () => ({ useTenantActions: () => [], TENANT_FX_ICONS: {} }));

const getTenant = vi.fn();
vi.mock('@/services/tenant-admin-service', () => ({
  tenantAdminService: {
    get: (...a: unknown[]) => getTenant(...a),
    getAt: vi.fn(),
  },
}));
const catalogForTenant = vi.fn();
vi.mock('@/services/app-store-service', () => ({
  appStoreService: { catalogForTenant: (...a: unknown[]) => catalogForTenant(...a) },
}));

const tenant: TenantDetail = {
  id: 't1',
  name: 'Tenant One',
  slug: 'tenant-one',
  status: 'ACTIVE',
  isPlatform: false,
  contactName: null,
  contactEmail: null,
  customDomain: null,
  userCount: 1,
  createdAt: '2026-11-01T00:00:00Z',
  notes: null,
  updatedAt: '2026-11-01T00:00:00Z',
};

function mod(name: string, status: StoreModule['status']): StoreModule {
  return { name, status } as StoreModule;
}

async function tabIds(): Promise<string[]> {
  const { result } = renderHook(() => useTenantForm('t1', false));
  await waitFor(() => expect(result.current.config).not.toBeNull());
  // Let the module lookup settle before reading the final tab list.
  await act(async () => {
    await new Promise((r) => setTimeout(r, 10));
  });
  return (result.current.config?.tabs ?? []).map((t) => t.id);
}

beforeEach(() => {
  vi.clearAllMocks();
  permissions = ['tenants.read', 'tenants.manage_modules'];
  getTenant.mockResolvedValue(tenant);
  catalogForTenant.mockResolvedValue([mod('planner3d', 'ACTIVE'), mod('omnichannel', null)]);
});

describe('useTenantForm: Planner companies tab gate', () => {
  it('shows the tab with the permission, a normal tenant and planner3d active', async () => {
    const { result } = renderHook(() => useTenantForm('t1', false));
    await waitFor(() =>
      expect((result.current.config?.tabs ?? []).map((t) => t.id)).toContain('planner-companies'),
    );
    expect(catalogForTenant).toHaveBeenCalledWith('t1');
  });

  it('hides the tab without tenants.manage_modules', async () => {
    permissions = ['tenants.read'];
    expect(await tabIds()).not.toContain('planner-companies');
  });

  it('hides the tab on the platform tenant', async () => {
    getTenant.mockResolvedValue({ ...tenant, isPlatform: true });
    expect(await tabIds()).not.toContain('planner-companies');
  });

  it('hides the tab when planner3d is not installed', async () => {
    catalogForTenant.mockResolvedValue([mod('planner3d', null)]);
    expect(await tabIds()).not.toContain('planner-companies');
  });

  it('hides the tab when planner3d is installed but turned off', async () => {
    catalogForTenant.mockResolvedValue([mod('planner3d', 'INACTIVE')]);
    expect(await tabIds()).not.toContain('planner-companies');
  });
});
