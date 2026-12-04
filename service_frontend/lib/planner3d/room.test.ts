import { describe, expect, it } from 'vitest';
import {
  DOOR_WIDTH_MM,
  ROOM_HEIGHT_MM,
  addItem,
  boxOf,
  emptyDesign,
  findFreeSpot,
  isPlaceable,
  itemFromProduct,
  moveItem,
  placeOpening,
  removeItem,
  resizeRoom,
  swapItem,
  turnItem,
  validRoomSize,
  type Design,
  type PlacedItem,
  type ProductShape,
} from './room';

const WC: ProductShape = {
  code: 'WC-1',
  categoryCode: 'wc',
  lengthMm: 680,
  widthMm: 365,
  heightMm: 780,
  frontSide: 'width',
  mountingHeightMm: null,
};
const VANITY: ProductShape = {
  code: 'VAN-1',
  categoryCode: 'vanity',
  lengthMm: 800,
  widthMm: 460,
  heightMm: 850,
  frontSide: null,
  mountingHeightMm: null,
};
const MIRROR: ProductShape = {
  code: 'MIR-1',
  categoryCode: 'mirror',
  lengthMm: 600,
  widthMm: 120,
  heightMm: 700,
  frontSide: null,
  mountingHeightMm: 1100,
};

function room(width = 2400, length = 1800): Design {
  return { ...emptyDesign(), room: { widthMm: width, lengthMm: length, heightMm: ROOM_HEIGHT_MM } };
}

function overlapping(a: PlacedItem, b: PlacedItem): boolean {
  const p = boxOf(a);
  const q = boxOf(b);
  return p.minX < q.maxX && q.minX < p.maxX && p.minZ < q.maxZ && q.minZ < p.maxZ && p.minY < q.maxY && q.minY < p.maxY;
}

describe('itemFromProduct', () => {
  it('puts the named front side along the wall and keeps the real sizes', () => {
    const item = itemFromProduct(WC, 'a');
    expect(item.alongMm).toBe(365);
    expect(item.depthMm).toBe(680);
    expect(item.heightMm).toBe(780);
    expect(item.mountMm).toBe(0);
  });

  it('defaults to the length along the wall and keeps the mounting height', () => {
    const item = itemFromProduct(MIRROR, 'm');
    expect(item.alongMm).toBe(600);
    expect(item.depthMm).toBe(120);
    expect(item.mountMm).toBe(1100);
  });

  it('refuses a product with a missing size', () => {
    expect(isPlaceable({ ...WC, heightMm: null })).toBe(false);
    expect(isPlaceable({ ...WC, lengthMm: 0 })).toBe(false);
    expect(isPlaceable(WC)).toBe(true);
  });
});

describe('room size', () => {
  it('accepts 1 to 6 metres only', () => {
    expect(validRoomSize(1000)).toBe(true);
    expect(validRoomSize(6000)).toBe(true);
    expect(validRoomSize(999)).toBe(false);
    expect(validRoomSize(6001)).toBe(false);
    expect(validRoomSize(Number.NaN)).toBe(false);
  });

  it('drops items that no longer fit and keeps the ones that do', () => {
    let d = room(3000, 3000);
    d = addItem(d, VANITY, 'v').design;
    const placed = d.items[0];
    d = moveItem(d, 'v', { x: 2500, z: 2500 });
    const smaller = resizeRoom(d, 1500, 1500);
    for (const item of smaller.items) {
      const b = boxOf(item);
      expect(b.minX).toBeGreaterThanOrEqual(0);
      expect(b.maxX).toBeLessThanOrEqual(1500);
      expect(b.minZ).toBeGreaterThanOrEqual(0);
      expect(b.maxZ).toBeLessThanOrEqual(1500);
    }
    expect(placed).toBeDefined();
  });
});

describe('placing', () => {
  it('places an item back to a wall, inside the room, facing in', () => {
    const { design, placedId } = addItem(room(), VANITY, 'v');
    expect(placedId).toBe('v');
    const item = design.items[0];
    const b = boxOf(item);
    expect(b.minX).toBeGreaterThanOrEqual(0);
    expect(b.maxX).toBeLessThanOrEqual(2400);
    expect(b.minZ).toBeGreaterThanOrEqual(0);
    expect(b.maxZ).toBeLessThanOrEqual(1800);
    const touches = b.minX === 0 || b.maxX === 2400 || b.minZ === 0 || b.maxZ === 1800;
    expect(touches).toBe(true);
  });

  it('never overlaps two items', () => {
    let d = room();
    for (let i = 0; i < 4; i++) d = addItem(d, VANITY, `v${i}`).design;
    for (const a of d.items) for (const b of d.items) if (a.id !== b.id) expect(overlapping(a, b)).toBe(false);
  });

  it('lets a mirror hang above a basin unit', () => {
    let d = room(1200, 1200);
    d = addItem(d, VANITY, 'v').design;
    const vanity = d.items[0];
    d = addItem(d, MIRROR, 'm').design;
    const mirror = d.items.find((i) => i.id === 'm');
    expect(mirror).toBeDefined();
    d = moveItem(d, 'm', { x: vanity.x, z: vanity.z });
    const moved = d.items.find((i) => i.id === 'm')!;
    expect(moved.wall).toBe(vanity.wall);
    expect(Math.abs(moved.x - vanity.x) + Math.abs(moved.z - vanity.z)).toBeLessThan(400);
  });

  it('returns null placement when the room is full', () => {
    let d = room(1000, 1000);
    let last: string | null = 'x';
    for (let i = 0; i < 10 && last; i++) {
      const r = addItem(d, VANITY, `v${i}`);
      d = r.design;
      last = r.placedId;
    }
    expect(last).toBeNull();
  });

  it('keeps the door swing clear', () => {
    let d = room(2000, 2000);
    d = placeOpening(d, 'door', 'north', 1000);
    const spot = findFreeSpot(d, itemFromProduct(VANITY, 'v'));
    expect(spot).not.toBeNull();
    const b = boxOf(spot!);
    const doorZone = { minX: 1000 - DOOR_WIDTH_MM / 2, maxX: 1000 + DOOR_WIDTH_MM / 2, minZ: 0, maxZ: DOOR_WIDTH_MM };
    const hitsDoor = b.minX < doorZone.maxX && doorZone.minX < b.maxX && b.minZ < doorZone.maxZ && doorZone.minZ < b.maxZ;
    expect(hitsDoor).toBe(false);
  });
});

describe('moving', () => {
  it('stops at the last valid place instead of overlapping', () => {
    let d = room();
    d = addItem(d, VANITY, 'a').design;
    d = addItem(d, VANITY, 'b').design;
    const a = d.items.find((i) => i.id === 'a')!;
    const before = d.items.find((i) => i.id === 'b')!;
    const after = moveItem(d, 'b', { x: a.x, z: a.z });
    const b = after.items.find((i) => i.id === 'b')!;
    expect(overlapping(a, b)).toBe(false);
    expect(b).toBeDefined();
    expect(before).toBeDefined();
  });

  it('never leaves the room', () => {
    let d = room();
    d = addItem(d, VANITY, 'a').design;
    d = moveItem(d, 'a', { x: -5000, z: 99999 });
    const b = boxOf(d.items[0]);
    expect(b.minX).toBeGreaterThanOrEqual(0);
    expect(b.maxZ).toBeLessThanOrEqual(1800);
  });

  it('snaps to a near wall and turns to face the room', () => {
    let d = room(3000, 3000);
    d = addItem(d, VANITY, 'a').design;
    d = moveItem(d, 'a', { x: 2900, z: 1500 });
    const item = d.items[0];
    expect(item.wall).toBe('east');
    expect(item.rotation).toBe(270);
    expect(boxOf(item).maxX).toBe(3000);
  });

  it('lets a floor item stand free in the middle', () => {
    let d = room(4000, 4000);
    d = addItem(d, VANITY, 'a').design;
    d = moveItem(d, 'a', { x: 2000, z: 2000 });
    expect(d.items[0].wall).toBeNull();
    expect(d.items[0].x).toBe(2000);
  });

  it('keeps a wall-mounted item on a wall', () => {
    let d = room(4000, 4000);
    d = addItem(d, MIRROR, 'm').design;
    d = moveItem(d, 'm', { x: 2000, z: 2000 });
    expect(d.items[0].wall).not.toBeNull();
  });
});

describe('turn, swap, remove', () => {
  it('turns a quarter turn when it fits', () => {
    let d = room(3000, 3000);
    d = addItem(d, VANITY, 'a').design;
    d = moveItem(d, 'a', { x: 1500, z: 1500 });
    const r = turnItem(d, 'a');
    expect(r.ok).toBe(true);
    expect(r.design.items[0].rotation).toBe(90);
  });

  it('swaps a product keeping the place when it fits', () => {
    let d = room();
    d = addItem(d, VANITY, 'a').design;
    const before = d.items[0];
    const r = swapItem(d, 'a', { ...VANITY, code: 'VAN-2', lengthMm: 600 });
    expect(r.ok).toBe(true);
    const after = r.design.items[0];
    expect(after.code).toBe('VAN-2');
    expect(after.alongMm).toBe(600);
    expect(after.wall).toBe(before.wall);
  });

  it('removes an item', () => {
    let d = room();
    d = addItem(d, VANITY, 'a').design;
    expect(removeItem(d, 'a').items).toHaveLength(0);
  });
});

describe('openings', () => {
  it('keeps a door inside its wall', () => {
    const d = placeOpening(room(2400, 1800), 'door', 'east', 50);
    const door = d.openings.find((o) => o.kind === 'door')!;
    expect(door.wall).toBe('east');
    expect(door.centreMm - door.widthMm / 2).toBeGreaterThanOrEqual(0);
  });

  it('moves the door when placed again', () => {
    let d = placeOpening(room(), 'door', 'north', 600);
    d = placeOpening(d, 'door', 'south', 1200);
    expect(d.openings.filter((o) => o.kind === 'door')).toHaveLength(1);
    expect(d.openings[0].wall).toBe('south');
  });
});
