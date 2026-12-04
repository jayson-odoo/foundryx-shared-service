/** Public bathroom planner (PLANNER-3D-PUBLIC-S1) - wire types of `/public/planner3d/{company}`. */

export interface PlannerPublicConfig {
  /** The company's display name (falls back to the tenant's). */
  displayName: string;
  logoUrl: string | null;
  primaryColor: string | null;
  rendersEnabled: boolean;
}

/** One catalogue product the planner can place (only products with an approved 3D model). */
export interface PlannerProduct {
  code: string;
  name: string;
  categoryCode: string;
  categoryName: string;
  lengthMm: number;
  widthMm: number;
  heightMm: number;
  thumbnailUrl: string | null;
  modelUrl: string;
  frontSide: 'length' | 'width' | null;
  mountingHeightMm: number | null;
  facingDeg: number | null;
  /** Decimal string, or null when the catalogue gives no price. */
  listPrice: string | null;
  currency: string | null;
}

export interface PlannerCategory {
  code: string;
  name: string;
  displayOrder: number | null;
}

export interface PlannerCatalogue {
  categories: PlannerCategory[];
  products: PlannerProduct[];
}
