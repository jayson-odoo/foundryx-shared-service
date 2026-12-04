import { ApiError, publicFetch } from '@/lib/api-client';
import type {
  PlannerCatalogue,
  PlannerCategory,
  PlannerProduct,
  PlannerPublicConfig,
} from '@/types/planner3d-public';
import type { PlannerPublicService } from './planner-public-service';

/** C1's product row as SS passes it through (snake_case, contract 7.2). */
export interface CatalogueProductRow {
  code: string;
  name: string;
  category_code: string;
  category_name: string;
  length_mm: number | null;
  width_mm: number | null;
  height_mm: number | null;
  thumbnail_url: string | null;
  model_url: string | null;
  front_side: string | null;
  mounting_height_mm: number | null;
  facing_deg: number | null;
  list_price: string | null;
  currency: string | null;
}

export interface CatalogueCategoryRow {
  code: string;
  name: string;
  parent_code: string | null;
  display_order: number | null;
}

function positive(value: number | null): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0;
}

/** C1 row to the planner's product; `null` for anything that cannot be placed (no grey boxes). */
export function toPlannerProduct(row: CatalogueProductRow): PlannerProduct | null {
  if (!row.model_url || !positive(row.length_mm) || !positive(row.width_mm) || !positive(row.height_mm)) {
    return null;
  }
  const price = row.list_price !== null && Number(row.list_price) > 0 ? row.list_price : null;
  return {
    code: row.code,
    name: row.name,
    categoryCode: row.category_code,
    categoryName: row.category_name,
    lengthMm: row.length_mm,
    widthMm: row.width_mm,
    heightMm: row.height_mm,
    thumbnailUrl: row.thumbnail_url,
    modelUrl: row.model_url,
    frontSide: row.front_side === 'width' ? 'width' : row.front_side === 'length' ? 'length' : null,
    mountingHeightMm: positive(row.mounting_height_mm) ? row.mounting_height_mm : null,
    facingDeg: typeof row.facing_deg === 'number' ? row.facing_deg : null,
    listPrice: price,
    currency: price ? row.currency : null,
  };
}

/** Categories that hold at least one placeable product, in the catalogue's order. */
export function placeableCategories(rows: CatalogueCategoryRow[], products: PlannerProduct[]): PlannerCategory[] {
  const used = new Set(products.map((p) => p.categoryCode));
  const named = new Map<string, PlannerCategory>();
  for (const row of rows) {
    if (used.has(row.code)) named.set(row.code, { code: row.code, name: row.name, displayOrder: row.display_order });
  }
  for (const product of products) {
    if (!named.has(product.categoryCode)) {
      named.set(product.categoryCode, { code: product.categoryCode, name: product.categoryName, displayOrder: null });
    }
  }
  return Array.from(named.values());
}

function base(company: string): string {
  return `/public/planner3d/${encodeURIComponent(company)}`;
}

/** The same shape the backend accepts; anything else (`..`, `/`, spaces) is not a page. */
const COMPANY_CODE = /^[A-Za-z0-9_-]{1,32}$/;

export const realPlannerPublicService: PlannerPublicService = {
  async config(company) {
    if (!COMPANY_CODE.test(company.trim())) return null;
    try {
      return await publicFetch<PlannerPublicConfig>(`${base(company)}/config`);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  },

  async catalogue(company): Promise<PlannerCatalogue> {
    const [products, categories] = await Promise.all([
      publicFetch<{ data: CatalogueProductRow[] }>(`${base(company)}/catalogue/products`),
      publicFetch<{ data: CatalogueCategoryRow[] }>(`${base(company)}/catalogue/categories`),
    ]);
    const placeable = products.data
      .map(toPlannerProduct)
      .filter((p): p is PlannerProduct => p !== null);
    return { products: placeable, categories: placeableCategories(categories.data, placeable) };
  },
};
