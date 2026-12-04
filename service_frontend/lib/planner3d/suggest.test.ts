import { describe, expect, it } from 'vitest';
import { SAMPLE_PRODUCTS } from '@/services/planner-public-service.mock';
import {
  ROOM_HEIGHT_MM,
  addItem,
  boxOf,
  openingZone,
  placeOpening,
  type Box3,
  type Design,
  type PlacedItem,
  type Wall,
} from './room';
import { suggestLayout, type SuggestCategory, type SuggestProduct } from './suggest';

/** The sample catalogue's categories, in catalogue order (as the mock service builds them). */
const SAMPLE_CATEGORIES: SuggestCategory[] = [];
for (const p of SAMPLE_PRODUCTS) {
  if (!SAMPLE_CATEGORIES.some((c) => c.code === p.categoryCode)) {
    SAMPLE_CATEGORIES.push({ code: p.categoryCode, name: p.categoryName, displayOrder: SAMPLE_CATEGORIES.length });
  }
}
const PRODUCTS: SuggestProduct[] = SAMPLE_PRODUCTS;

function room(widthMm: number, lengthMm: number): Design {
  return { room: { widthMm, lengthMm, heightMm: ROOM_HEIGHT_MM }, openings: [], items: [] };
}

/** A fresh, deterministic id source per call. */
function counter(): () => string {
  let n = 0;
  return () => `s${++n}`;
}

function overlap(a: Box3, b: Box3): boolean {
  const e = 0.5;
  return (
    a.minX < b.maxX - e && b.minX < a.maxX - e &&
    a.minZ < b.maxZ - e && b.minZ < a.maxZ - e &&
    a.minY < b.maxY - e && b.minY < a.maxY - e
  );
}

/** Every item inside the room, no 3D overlap, clear of every opening zone. */
function expectValid(design: Design): void {
  const { widthMm, lengthMm, heightMm } = design.room;
  design.items.forEach((item, i) => {
    const box = boxOf(item);
    expect(box.minX).toBeGreaterThanOrEqual(-0.5);
    expect(box.minZ).toBeGreaterThanOrEqual(-0.5);
    expect(box.maxX).toBeLessThanOrEqual(widthMm + 0.5);
    expect(box.maxZ).toBeLessThanOrEqual(lengthMm + 0.5);
    expect(box.maxY).toBeLessThanOrEqual(heightMm + 0.5);
    for (const opening of design.openings) expect(overlap(box, openingZone(design.room, opening))).toBe(false);
    design.items.forEach((other, j) => {
      if (j !== i) expect(overlap(box, boxOf(other))).toBe(false);
    });
  });
}

function added(design: Design, ids: string[]): PlacedItem[] {
  return ids.map((id) => {
    const item = design.items.find((candidate) => candidate.id === id);
    if (!item) throw new Error(`added id ${id} not in design`);
    return item;
  });
}

function along(wall: Wall, item: PlacedItem): number {
  return wall === 'north' || wall === 'south' ? item.x : item.z;
}

function product(code: string, categoryCode: string, sizes: [number | null, number | null, number | null], mount: number | null = null): SuggestProduct {
  return { code, categoryCode, lengthMm: sizes[0], widthMm: sizes[1], heightMm: sizes[2], frontSide: null, mountingHeightMm: mount };
}

describe('suggestLayout', () => {
  it('places at most one product per category, every one backed to a wall and valid', () => {
    const result = suggestLayout(room(4000, 4000), PRODUCTS, SAMPLE_CATEGORIES, counter());
    const items = added(result.design, result.addedIds);
    const cats = items.map((item) => item.categoryCode);
    expect(new Set(cats).size).toBe(cats.length);
    expect(cats.sort()).toEqual(SAMPLE_CATEGORIES.map((c) => c.code).sort());
    for (const item of items) expect(item.wall).not.toBeNull();
    expect(result.leftOut).toEqual([]);
    expectValid(result.design);
  });

  it('ignores categories with no placeable product and skips products without sizes', () => {
    const products = [...PRODUCTS, product('DEC-1', 'decor', [null, 300, 300]), product('BAS-NOSIZE', 'basins', [null, null, null])];
    const categories = [...SAMPLE_CATEGORIES, { code: 'decor', name: 'Decor', displayOrder: null }];
    const result = suggestLayout(room(4000, 4000), products, categories, counter());
    const items = added(result.design, result.addedIds);
    expect(items.some((item) => item.categoryCode === 'decor')).toBe(false);
    expect(items.some((item) => item.code === 'BAS-NOSIZE')).toBe(false);
    expect(result.leftOut).not.toContain('decor');
  });

  it('tries a category in catalogue order and takes the first product that fits', () => {
    const products = [product('BIG', 'cabinets', [5000, 500, 800]), product('SMALL', 'cabinets', [700, 500, 800])];
    const result = suggestLayout(room(2000, 2000), products, [{ code: 'cabinets', name: 'Cabinets' }], counter());
    expect(added(result.design, result.addedIds).map((item) => item.code)).toEqual(['SMALL']);
    expect(result.leftOut).toEqual([]);
  });

  it('packs floor items largest footprint first, then wall-mounted ones', () => {
    const result = suggestLayout(room(4000, 4000), PRODUCTS, SAMPLE_CATEGORIES, counter());
    const order = added(result.design, result.addedIds).map((item) => item.categoryCode);
    // footprints: bathtub 1700x750 > shower 900x900 > basin 800x460 > toilet 380x680 > storage 400x350; mirror is mounted
    expect(order).toEqual(['bathtubs', 'showers', 'basins', 'toilets', 'storage', 'mirrors']);
    const [first] = added(result.design, result.addedIds);
    expect(first.wall).toBe('north');
    expect(first.x).toBe(850);
  });

  it('orders floor categories with equal footprint by category order', () => {
    const products = [product('B-1', 'b', [600, 400, 800]), product('A-1', 'a', [400, 600, 800])];
    const categories: SuggestCategory[] = [{ code: 'b', name: 'B' }, { code: 'a', name: 'A' }];
    const result = suggestLayout(room(3000, 3000), products, categories, counter());
    expect(added(result.design, result.addedIds).map((item) => item.categoryCode)).toEqual(['b', 'a']);
  });

  it('hangs the mirror above the narrowest floor item at least as wide, on the same wall', () => {
    const result = suggestLayout(room(4000, 4000), PRODUCTS, SAMPLE_CATEGORIES, counter());
    const items = added(result.design, result.addedIds);
    const mirror = items.find((item) => item.categoryCode === 'mirrors');
    const basin = items.find((item) => item.categoryCode === 'basins');
    expect(mirror && basin).toBeTruthy();
    if (!mirror || !basin || !basin.wall) return;
    expect(mirror.mountMm).toBe(1150);
    expect(mirror.wall).toBe(basin.wall);
    expect(along(basin.wall, mirror)).toBe(along(basin.wall, basin));
    expectValid(result.design);
  });

  it('moves the mirror to a free wall spot when a window takes the place above the basin', () => {
    const products = [product('BAS', 'basins', [800, 460, 850]), product('MIR', 'mirrors', [600, 140, 700], 1150)];
    const categories: SuggestCategory[] = [{ code: 'basins', name: 'Basin cabinets' }, { code: 'mirrors', name: 'Mirrors' }];
    // The basin lands first on the north wall at 400 mm (below the 900 mm sill); the window sits above it.
    const withWindow = placeOpening(room(3000, 3000), 'window', 'north', 400);
    const result = suggestLayout(withWindow, products, categories, counter());
    const items = added(result.design, result.addedIds);
    const basin = items.find((item) => item.code === 'BAS');
    const mirror = items.find((item) => item.code === 'MIR');
    expect(basin?.wall).toBe('north');
    expect(basin?.x).toBe(400);
    expect(mirror).toBeDefined();
    expect(mirror && mirror.wall === 'north' && mirror.x === 400).toBe(false);
    expectValid(result.design);
  });

  it('never moves the mirror on to a wider floor item when the narrowest one is blocked (crew-pass 6x6 case)', () => {
    let design = placeOpening(room(6000, 6000), 'door', 'south', 3000);
    design = placeOpening(design, 'window', 'north', 3000);
    const result = suggestLayout(design, PRODUCTS, SAMPLE_CATEGORIES, counter());
    const items = added(result.design, result.addedIds);
    const mirror = items.find((item) => item.categoryCode === 'mirrors');
    const basin = items.find((item) => item.categoryCode === 'basins');
    expect(mirror && basin).toBeTruthy();
    if (!mirror || !basin || !basin.wall || !mirror.wall) return;
    const hosts = items.filter((item) => item.mountMm === 0 && item.code !== basin.code && item.wall === mirror.wall);
    // Above the basin cabinet, or on its own: never above another floor item.
    const aboveOther = hosts.some((host) => along(mirror.wall as Wall, host) === along(mirror.wall as Wall, mirror));
    expect(aboveOther).toBe(false);
    expectValid(result.design);
  });

  it('keeps a mirror that has no host off every other floor item (crew-pass 6x6 re-check)', () => {
    let design = placeOpening(room(6000, 6000), 'door', 'south', 3000);
    design = placeOpening(design, 'window', 'north', 3000);
    const result = suggestLayout(design, PRODUCTS, SAMPLE_CATEGORIES, counter());
    const items = added(result.design, result.addedIds);
    const mirror = items.find((item) => item.categoryCode === 'mirrors');
    expect(mirror).toBeDefined();
    if (!mirror) return;
    const m = boxOf(mirror);
    const under = items.filter((item) => {
      if (item.mountMm > 0) return false;
      const b = boxOf(item);
      return m.minX < b.maxX && b.minX < m.maxX && m.minZ < b.maxZ && b.minZ < m.maxZ;
    });
    expect(under.map((item) => item.categoryCode)).toEqual([]);
    expectValid(result.design);
  });

  it('puts a mounted item on a free wall spot when no floor item is wide enough', () => {
    const products = [product('NARROW', 'stools', [300, 300, 450]), product('MIR', 'mirrors', [600, 140, 700], 1150)];
    const categories: SuggestCategory[] = [{ code: 'stools', name: 'Stools' }, { code: 'mirrors', name: 'Mirrors' }];
    const result = suggestLayout(room(3000, 3000), products, categories, counter());
    const items = added(result.design, result.addedIds);
    const mirror = items.find((item) => item.code === 'MIR');
    expect(mirror?.wall).not.toBeNull();
    expect(mirror?.wall).not.toBeUndefined();
    expectValid(result.design);
  });

  it('keeps items already in the room and does not add their category again', () => {
    const basin = PRODUCTS.find((p) => p.code === 'SMP-VAN-60');
    if (!basin) throw new Error('sample basin missing');
    const start = addItem(room(4000, 4000), basin, 'mine').design;
    const before = structuredClone(start.items);
    const result = suggestLayout(start, PRODUCTS, SAMPLE_CATEGORIES, counter());
    expect(result.design.items.slice(0, before.length)).toEqual(before);
    expect(result.design.items.filter((item) => item.categoryCode === 'basins')).toHaveLength(1);
    expect(result.addedIds).not.toContain('mine');
    expectValid(result.design);
  });

  it('is deterministic', () => {
    const design = placeOpening(room(3000, 2500), 'door', 'south', 1500);
    const a = suggestLayout(design, PRODUCTS, SAMPLE_CATEGORIES, counter());
    const b = suggestLayout(design, PRODUCTS, SAMPLE_CATEGORIES, counter());
    expect(a.design).toEqual(b.design);
    expect(a.addedIds).toEqual(b.addedIds);
    expect(a.leftOut).toEqual(b.leftOut);
  });

  it('leaves a tiny room unchanged and names every category when nothing fits', () => {
    const design = placeOpening(room(1000, 1000), 'door', 'north', 500);
    const floorOnly = PRODUCTS.filter((p) => !p.mountingHeightMm);
    const categories = SAMPLE_CATEGORIES.filter((c) => floorOnly.some((p) => p.categoryCode === c.code));
    const result = suggestLayout(design, floorOnly, categories, counter());
    expect(result.design).toBe(design);
    expect(result.addedIds).toEqual([]);
    expect(result.leftOut).toEqual(categories.map((c) => c.code));
  });

  it('names exactly the categories that did not fit', () => {
    const result = suggestLayout(room(1500, 1500), PRODUCTS, SAMPLE_CATEGORIES, counter());
    expect(result.leftOut).toEqual(['bathtubs']);
    const placed = added(result.design, result.addedIds).map((item) => item.categoryCode);
    expect(placed).not.toContain('bathtubs');
    expect(placed.length).toBe(SAMPLE_CATEGORIES.length - 1);
    expectValid(result.design);
  });

  it('keeps every item clear of a door centred on the north wall', () => {
    const design = placeOpening(room(3000, 3000), 'door', 'north', 1500);
    const result = suggestLayout(design, PRODUCTS, SAMPLE_CATEGORIES, counter());
    const zone = openingZone(design.room, design.openings[0]);
    expect(result.addedIds.length).toBeGreaterThan(0);
    for (const item of result.design.items) expect(overlap(boxOf(item), zone)).toBe(false);
    expectValid(result.design);
  });

  it('suggests for the sample catalogue in a 6 x 6 m room in under 100 ms', () => {
    const design = placeOpening(room(6000, 6000), 'door', 'north', 3000);
    const t0 = performance.now();
    const result = suggestLayout(design, PRODUCTS, SAMPLE_CATEGORIES, counter());
    expect(performance.now() - t0).toBeLessThan(100);
    expect(result.addedIds.length).toBe(SAMPLE_CATEGORIES.length);
  });
});
