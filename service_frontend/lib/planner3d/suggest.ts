/**
 * "Suggest a layout" for the public bathroom planner (PLANNER-3D-PUB-S2).
 *
 * A plain first-fit box packer, no AI and no server call: it fills the room
 * with at most one product of each catalogue category, at the catalogue's
 * real sizes, on top of slice 1's room rules (`fits`, `againstWall`), so a
 * suggestion obeys exactly the rules a hand-placed item does.
 *
 * - Data-driven: categories and products come from the catalogue; no
 *   category is named in code. Within a category the catalogue order wins.
 * - Floor items first, largest footprint first, each with its back to a wall
 *   (the middle of the floor stays free). Wall-mounted items follow and hang
 *   above the narrowest floor item at least as wide (a mirror over a basin
 *   cabinet), else at the first free wall spot with no floor item under it,
 *   else at the first free wall spot.
 * - Additive: the items already in the room stay where they are and their
 *   categories are not added again.
 * - Deterministic: the same room, openings and catalogue give the same layout.
 */
import {
  againstWall,
  alongOf,
  boxOf,
  fits,
  isPlaceable,
  itemFromProduct,
  wallSpot,
  type Design,
  type PlacedItem,
  type ProductShape,
  type Wall,
} from './room';

/** Rounding slack (mm), as in room.ts. */
const EPS = 0.5;

export interface SuggestCategory {
  code: string;
  name: string;
  displayOrder?: number | null;
}

export interface SuggestProduct extends ProductShape {
  name?: string;
}

export interface SuggestResult {
  /** The suggested design; the same object as the input when nothing was added. */
  design: Design;
  /** Ids of the added items, in placement order. */
  addedIds: string[];
  /** Codes of the categories that had products but none fitted, in category order. */
  leftOut: string[];
}

interface Candidate {
  categoryCode: string;
  order: number;
  products: SuggestProduct[];
  mounted: boolean;
  footprint: number;
}

function isMounted(product: ProductShape): boolean {
  return typeof product.mountingHeightMm === 'number' && product.mountingHeightMm > 0;
}

function footprintOf(product: ProductShape): number {
  const item = itemFromProduct(product, '');
  return item.alongMm * item.depthMm;
}

/** Category order: `displayOrder` when given, else the order of the list; unknown categories go last in product order. */
function categoryRank(categories: SuggestCategory[]): Map<string, number> {
  const ranked = categories
    .map((category, index) => ({ code: category.code, key: category.displayOrder ?? Number.MAX_SAFE_INTEGER, index }))
    .sort((a, b) => a.key - b.key || a.index - b.index);
  return new Map(ranked.map((entry, index) => [entry.code, index]));
}

function candidatesFor(design: Design, products: SuggestProduct[], categories: SuggestCategory[]): Candidate[] {
  const present = new Set(design.items.map((item) => item.categoryCode));
  const rank = categoryRank(categories);
  const byCategory = new Map<string, SuggestProduct[]>();
  for (const product of products) {
    if (present.has(product.categoryCode) || !isPlaceable(product)) continue;
    const list = byCategory.get(product.categoryCode);
    if (list) list.push(product);
    else byCategory.set(product.categoryCode, [product]);
  }
  let unknown = rank.size;
  const out: Candidate[] = [];
  byCategory.forEach((list, categoryCode) => {
    const order = rank.get(categoryCode) ?? unknown++;
    out.push({ categoryCode, order, products: list, mounted: isMounted(list[0]), footprint: footprintOf(list[0]) });
  });
  const floor = out.filter((c) => !c.mounted).sort((a, b) => b.footprint - a.footprint || a.order - b.order);
  const mounted = out.filter((c) => c.mounted).sort((a, b) => a.order - b.order);
  return [...floor, ...mounted];
}

/**
 * Above the narrowest floor item on a wall that is at least as wide (items of that same width tie); else null.
 * A wider item is never tried instead: a mirror goes above the basin cabinet or on its own wall spot, never
 * above a shower tray because a window blocks the basin spot.
 */
function aboveFloorItem(design: Design, item: PlacedItem): PlacedItem | null {
  const hosts = design.items.filter((host) => host.wall !== null && host.mountMm === 0 && host.alongMm + EPS >= item.alongMm);
  if (hosts.length === 0) return null;
  const narrowest = Math.min(...hosts.map((host) => host.alongMm));
  for (const host of hosts.filter((candidate) => candidate.alongMm <= narrowest + EPS)) {
    const wall = host.wall as Wall;
    const candidate = againstWall(design.room, item, wall, alongOf(wall, host));
    if (fits(design, candidate)) return candidate;
  }
  return null;
}

/** True when no floor item stands under the wall-mounted spot (seen from above). */
function clearOfFloorItems(design: Design, spot: PlacedItem): boolean {
  const a = boxOf(spot);
  return design.items.every((other) => {
    if (other.mountMm > 0) return true;
    const b = boxOf(other);
    return !(a.minX < b.maxX - EPS && b.minX < a.maxX - EPS && a.minZ < b.maxZ - EPS && b.minZ < a.maxZ - EPS);
  });
}

export function suggestLayout(
  design: Design,
  products: SuggestProduct[],
  categories: SuggestCategory[],
  newId: () => string,
): SuggestResult {
  let next = design;
  const addedIds: string[] = [];
  const leftOut: { code: string; order: number }[] = [];
  for (const candidate of candidatesFor(design, products, categories)) {
    let placed: PlacedItem | null = null;
    for (const product of candidate.products) {
      const item = itemFromProduct(product, '');
      placed = isMounted(product)
        ? (aboveFloorItem(next, item) ?? wallSpot(next, item, (spot) => clearOfFloorItems(next, spot)) ?? wallSpot(next, item))
        : wallSpot(next, item);
      if (placed) break;
    }
    if (!placed) {
      leftOut.push({ code: candidate.categoryCode, order: candidate.order });
      continue;
    }
    const id = newId();
    next = { ...next, items: [...next.items, { ...placed, id }] };
    addedIds.push(id);
  }
  return {
    design: addedIds.length > 0 ? next : design,
    addedIds,
    leftOut: leftOut.sort((a, b) => a.order - b.order).map((entry) => entry.code),
  };
}
