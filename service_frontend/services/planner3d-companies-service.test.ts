import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '@/lib/api-client';
import { realPlanner3dCompaniesService as svc } from './planner3d-companies-service.real';

const apiFetch = vi.fn();
vi.mock('@/lib/api-client', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api-client')>('@/lib/api-client');
  return { ...actual, apiFetch: (...a: unknown[]) => apiFetch(...a) };
});

const row = { id: 'c1', tenantId: 't1', code: 'acme', displayName: 'Acme', active: true };

beforeEach(() => {
  apiFetch.mockReset();
});

describe('planner3d companies service (real)', () => {
  it('lists the tenant companies', async () => {
    apiFetch.mockResolvedValue([row]);
    await expect(svc.list('t1')).resolves.toEqual([row]);
    expect(apiFetch).toHaveBeenCalledWith('/planner3d/platform/tenants/t1/companies');
  });

  it('creates with POST and the code + display name body', async () => {
    apiFetch.mockResolvedValue(row);
    await svc.create('t1', { code: 'acme', displayName: 'Acme' });
    expect(apiFetch).toHaveBeenCalledWith('/planner3d/platform/tenants/t1/companies', {
      method: 'POST',
      body: JSON.stringify({ code: 'acme', displayName: 'Acme' }),
    });
  });

  it('updates with PATCH on the company path', async () => {
    apiFetch.mockResolvedValue({ ...row, active: false });
    await svc.update('t1', 'c1', { displayName: 'Acme', active: false });
    expect(apiFetch).toHaveBeenCalledWith('/planner3d/platform/tenants/t1/companies/c1', {
      method: 'PATCH',
      body: JSON.stringify({ displayName: 'Acme', active: false }),
    });
  });

  it('passes the backend refusal through as the error message', async () => {
    apiFetch.mockRejectedValue(new ApiError('This code is already registered.', 409, null, undefined, 'code'));
    await expect(svc.create('t1', { code: 'acme', displayName: null })).rejects.toMatchObject({
      status: 409,
      message: 'This code is already registered.',
    });
  });
});
