/** A public-planner company code a platform operator binds to a tenant
 *  (planner3d module contract 7.1 and 8). The code is fixed once registered. */
export interface Planner3dCompany {
  id: string;
  tenantId: string;
  code: string;
  displayName: string | null;
  active: boolean;
}

export interface Planner3dCompanyCreate {
  code: string;
  displayName: string | null;
}

export interface Planner3dCompanyUpdate {
  displayName?: string | null;
  active?: boolean;
}
