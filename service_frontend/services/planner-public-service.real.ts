import { ApiError, publicFetch } from '@/lib/api-client';
import type {
  PlannerCatalogue,
  PlannerCategory,
  PlannerProduct,
  PlannerPublicConfig,
  PlannerRender,
  PlannerRenderResult,
  PlannerSaveResult,
  PlannerSavedDesign,
  PlannerSharedDesign,
  PlannerViewCapture,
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

const DESIGN_ID = /^dsn_[A-Za-z0-9_-]{1,60}$/;

function stringList(value: unknown, key: string): string[] {
  const list = value && typeof value === 'object' ? (value as Record<string, unknown>)[key] : null;
  return Array.isArray(list) ? list.filter((v): v is string => typeof v === 'string') : [];
}

function saveFailure(error: unknown): PlannerSaveResult {
  if (!(error instanceof ApiError)) return { ok: false, kind: 'error' };
  if (error.status === 422 && error.code === 'unavailable_products') {
    return { ok: false, kind: 'unavailable', codes: stringList(error.details, 'unavailableCodes') };
  }
  if (error.status === 422) return { ok: false, kind: 'fields', fields: stringList(error.details, 'fields') };
  if (error.status === 429) return { ok: false, kind: 'busy' };
  if (error.status === 404) return { ok: false, kind: 'gone' };
  return { ok: false, kind: 'error' };
}

function renderFailure(error: unknown, poll = false): PlannerRenderResult {
  if (!(error instanceof ApiError)) return { ok: false, kind: 'error' };
  // A 429 on the POST is the render limit; on the GET poll it only means "slow down".
  if (error.status === 429) return poll ? { ok: false, kind: 'busy' } : { ok: false, kind: 'limit' };
  if (error.status === 409 && error.code === 'renders_unavailable') return { ok: false, kind: 'unavailable' };
  if (error.status === 404) return { ok: false, kind: 'gone' };
  return { ok: false, kind: 'error' };
}

/** The multipart Save body: `payload` JSON (with `views`) and three PNG parts per view (S5-AC-01). */
export function captureForm(body: Record<string, unknown>, captures: PlannerViewCapture[]): FormData {
  const form = new FormData();
  form.append(
    'payload',
    JSON.stringify({ ...body, views: captures.map((c) => ({ name: c.name, maskColours: c.maskColours })) }),
  );
  for (const capture of captures) {
    for (const role of ['scene', 'depth', 'mask'] as const) {
      form.append(`capture:${capture.name}:${role}`, capture[role], `${capture.name}-${role}.png`);
    }
  }
  return form;
}

function designPath(company: string, designId: string): string {
  return `${base(company)}/designs/${encodeURIComponent(designId)}`;
}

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

  async saveDesign(company, input, edit, captures = null) {
    // Contact consent is the dialog's required tick; marketing has no tick on screen (contract 7.3).
    // The honeypot field rides empty, as on the public forms.
    const fields = { ...input, consent: { contact: true, marketing: false }, _hp_company: '' };
    // publicFetch leaves Content-Type off a FormData body (the browser sets the boundary).
    const body = captures && captures.length > 0 ? captureForm(fields, captures) : JSON.stringify(fields);
    try {
      const saved = edit
        ? await publicFetch<PlannerSavedDesign>(`${base(company)}/designs/${encodeURIComponent(edit.designId)}`, {
            method: 'PUT',
            body,
            headers: { 'X-Planner3d-Edit-Token': edit.editToken },
          })
        : await publicFetch<PlannerSavedDesign>(`${base(company)}/designs`, { method: 'POST', body });
      return { ok: true, saved };
    } catch (error) {
      return saveFailure(error);
    }
  },

  async design(company, designId) {
    if (!COMPANY_CODE.test(company.trim()) || !DESIGN_ID.test(designId)) return null;
    try {
      return await publicFetch<PlannerSharedDesign>(`${base(company)}/designs/${encodeURIComponent(designId)}`);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  },

  async startRender(company, edit, input) {
    try {
      const render = await publicFetch<PlannerRender>(`${designPath(company, edit.designId)}/renders`, {
        method: 'POST',
        body: JSON.stringify({ view: input.view, prompt: input.prompt }),
        headers: { 'X-Planner3d-Edit-Token': edit.editToken },
      });
      return { ok: true, render };
    } catch (error) {
      return renderFailure(error);
    }
  },

  async render(company, edit, jobId) {
    try {
      const render = await publicFetch<PlannerRender>(
        `${designPath(company, edit.designId)}/renders/${encodeURIComponent(jobId)}`,
        { headers: { 'X-Planner3d-Edit-Token': edit.editToken } },
      );
      return { ok: true, render };
    } catch (error) {
      return renderFailure(error, true);
    }
  },
};
