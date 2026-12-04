/** Public bathroom planner (PLANNER-3D-PUBLIC-S1) - wire types of `/public/planner3d/{company}`. */

export interface PlannerPublicConfig {
  /** The company's display name (falls back to the tenant's). */
  displayName: string;
  logoUrl: string | null;
  primaryColor: string | null;
  rendersEnabled: boolean;
  /** The one consent tick of the Save dialog; names the company by its display name. */
  consentText: string;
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

/** Save (PLANNER-3D-PUB-S3, contract 7.3): codes and quantities only, never a price. */
export interface PlannerSaveLine {
  lineId: string;
  productCode: string;
  quantity: number;
  zone: string | null;
}

export interface PlannerPerson {
  name: string;
  mobile: string;
  email: string;
}

export interface PlannerSaveInput {
  ref: string | null;
  person: PlannerPerson;
  room: { shape: 'rectangle'; widthMm: number; lengthMm: number; heightMm: number };
  lines: PlannerSaveLine[];
  /** The planner's own scene document (the design itself); stored as is. */
  scene: unknown;
}

export interface PlannerSavedDesign {
  designId: string;
  revision: number;
  editToken: string;
  shareUrl: string;
}

/** What this browser holds to save the same design again. */
export interface PlannerEditKey {
  designId: string;
  editToken: string;
}

export type PlannerSaveResult =
  | { ok: true; saved: PlannerSavedDesign }
  | { ok: false; kind: 'fields'; fields: string[] }
  | { ok: false; kind: 'unavailable'; codes: string[] }
  | { ok: false; kind: 'busy' }
  | { ok: false; kind: 'gone' }
  | { ok: false; kind: 'error' };

/** A saved design read through its share link (never the person or the consent). */
export interface PlannerSharedDesign {
  designId: string;
  revision: number;
  ref: string | null;
  room: unknown;
  lines: unknown;
  scene: unknown;
  savedAt: string;
}
