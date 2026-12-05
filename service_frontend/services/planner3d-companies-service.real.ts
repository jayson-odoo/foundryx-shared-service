/**
 * Real planner companies service - FastAPI operator routes under
 * `/planner3d/platform` (`service_backend/modules/planner3d/routers/operator.py`).
 */
import { apiFetch } from '@/lib/api-client';
import type {
  Planner3dCompany,
  Planner3dCompanyCreate,
  Planner3dCompanyUpdate,
} from '@/types/planner3d-companies';
import type { Planner3dCompaniesService } from './planner3d-companies-service';

const base = (tenantId: string) =>
  `/planner3d/platform/tenants/${encodeURIComponent(tenantId)}/companies`;

export const realPlanner3dCompaniesService: Planner3dCompaniesService = {
  list(tenantId: string) {
    return apiFetch<Planner3dCompany[]>(base(tenantId));
  },
  create(tenantId: string, body: Planner3dCompanyCreate) {
    return apiFetch<Planner3dCompany>(base(tenantId), {
      method: 'POST',
      body: JSON.stringify(body),
    });
  },
  update(tenantId: string, companyId: string, body: Planner3dCompanyUpdate) {
    return apiFetch<Planner3dCompany>(`${base(tenantId)}/${encodeURIComponent(companyId)}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    });
  },
};
