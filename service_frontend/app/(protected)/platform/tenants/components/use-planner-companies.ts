'use client';

import { useCallback, useMemo, useState } from 'react';
import { planner3dCompaniesService } from '@/services/planner3d-companies-service';
import type {
  Planner3dCompany,
  Planner3dCompanyCreate,
  Planner3dCompanyUpdate,
} from '@/types/planner3d-companies';

export interface UsePlannerCompaniesResult {
  /** Bumps after every successful write; the list refetches on change. */
  refreshKey: number;
  list: () => Promise<Planner3dCompany[]>;
  create: (body: Planner3dCompanyCreate) => Promise<Planner3dCompany>;
  update: (companyId: string, body: Planner3dCompanyUpdate) => Promise<Planner3dCompany>;
}

/** A tenant's public-planner company codes (operator console, contract 8). */
export function usePlannerCompanies(tenantId: string): UsePlannerCompaniesResult {
  const [refreshKey, setRefreshKey] = useState(0);
  const bump = useCallback(() => setRefreshKey((n) => n + 1), []);

  const list = useCallback(() => planner3dCompaniesService.list(tenantId), [tenantId]);
  const create = useCallback(
    async (body: Planner3dCompanyCreate) => {
      const created = await planner3dCompaniesService.create(tenantId, body);
      bump();
      return created;
    },
    [tenantId, bump],
  );
  const update = useCallback(
    async (companyId: string, body: Planner3dCompanyUpdate) => {
      const updated = await planner3dCompaniesService.update(tenantId, companyId, body);
      bump();
      return updated;
    },
    [tenantId, bump],
  );

  return useMemo(() => ({ refreshKey, list, create, update }), [refreshKey, list, create, update]);
}
