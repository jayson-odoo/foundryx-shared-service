/**
 * Planner companies service - the operator console's boundary for a tenant's
 * public-planner company codes (planner3d contract section 8). The barrel binds
 * the REAL api-client implementation. Platform key `tenants.manage_modules` +
 * platform-tenant membership is the backend gate.
 */
import type {
  Planner3dCompany,
  Planner3dCompanyCreate,
  Planner3dCompanyUpdate,
} from '@/types/planner3d-companies';
import { realPlanner3dCompaniesService } from './planner3d-companies-service.real';

export interface Planner3dCompaniesService {
  list(tenantId: string): Promise<Planner3dCompany[]>;
  /** Refused (409/422) when the code is taken or invalid; the message says why. */
  create(tenantId: string, body: Planner3dCompanyCreate): Promise<Planner3dCompany>;
  update(tenantId: string, companyId: string, body: Planner3dCompanyUpdate): Promise<Planner3dCompany>;
}

export const planner3dCompaniesService: Planner3dCompaniesService = realPlanner3dCompaniesService;
