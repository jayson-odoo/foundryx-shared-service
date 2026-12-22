/**
 * The public bathroom planner's room rules (PLANNER-3D-PUBLIC-S1, D10).
 *
 * Pure and framework-free so every rule the homeowner relies on is unit
 * tested: items keep their real catalogue size, never overlap (a true 3D box
 * check, so a mirror may hang above a basin unit), never block the door swing
 * or cover a window, and never leave the room. Turns are quarter turns only,
 * so every footprint is an axis-aligned box.
 *
 * Plan coordinates are millimetres: x runs along the room's width (0..W),
 * z along its length (0..L), y up. An item's (x, z) is the centre of its
 * footprint. `rotation` is the turn about y that points the item's front:
 * 0 = +z (back to the north wall), 90 = +x (back to west), 180 = -z (back to
 * south), 270 = -x (back to east). The 3D view uses the same numbers.
 */

export type Wall = 'north' | 'south' | 'west' | 'east';
export type Rotation = 0 | 90 | 180 | 270;
export type OpeningKind = 'door' | 'window';

export const WALLS: readonly Wall[] = ['north', 'west', 'east', 'south'];
export const ROOM_HEIGHT_MM = 2600;
export const MIN_ROOM_MM = 1000;
export const MAX_ROOM_MM = 6000;
export const DOOR_WIDTH_MM = 800;
export const DOOR_HEIGHT_MM = 2100;
export const WINDOW_WIDTH_MM = 600;
export const WINDOW_SILL_MM = 900;
export const WINDOW_TOP_MM = 2100;
/** How close (mm) a dragged floor item comes to a wall before it snaps back to it. */
export const SNAP_MM = 150;
/** Step (mm) when searching for a free spot. */
export const SEARCH_STEP_MM = 50;

const WALL_ROTATION: Record<Wall, Rotation> = { north: 0, west: 90, south: 180, east: 270 };
const EPS = 0.5;

export interface RoomSize {
  widthMm: number;
  lengthMm: number;
  heightMm: number;
}

export interface Opening {
  kind: OpeningKind;
  wall: Wall;
  /** Centre of the opening, measured along its wall from the wall's start (x for north/south, z for west/east). */
  centreMm: number;
  widthMm: number;
}

/** The catalogue facts the planner needs from one product (C1 shape, camelCase). */
export interface ProductShape {
  code: string;
  categoryCode: string;
  lengthMm: number | null;
  widthMm: number | null;
  heightMm: number | null;
  /** Which catalogue side runs along the wall (`length` default). */
  frontSide: 'length' | 'width' | null;
  /** Height above the floor (mm); null or 0 = stands on the floor. */
  mountingHeightMm: number | null;
}

export interface PlacedItem {
  id: string;
  code: string;
  categoryCode: string;
  alongMm: number;
  depthMm: number;
  heightMm: number;
  mountMm: number;
  x: number;
  z: number;
  rotation: Rotation;
  /** The wall its back rests on, or null when it stands free. */
  wall: Wall | null;
}

export interface Design {
  room: RoomSize;
  openings: Opening[];
  items: PlacedItem[];
}

export interface Box3 {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  minZ: number;
  maxZ: number;
}

export interface Point {
  x: number;
  z: number;
}

export function emptyDesign(): Design {
  return { room: { widthMm: 2400, lengthMm: 1800, heightMm: ROOM_HEIGHT_MM }, openings: [], items: [] };
}

export function validRoomSize(mm: number): boolean {
  return Number.isFinite(mm) && mm >= MIN_ROOM_MM && mm <= MAX_ROOM_MM;
}

function positive(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0;
}

/** A product can be placed only with all three real sizes. */
export function isPlaceable(product: ProductShape): boolean {
  return positive(product.lengthMm) && positive(product.widthMm) && positive(product.heightMm);
}

export function itemFromProduct(product: ProductShape, id: string): PlacedItem {
  const length = product.lengthMm ?? 0;
  const width = product.widthMm ?? 0;
  const widthFront = product.frontSide === 'width';
  return {
    id,
    code: product.code,
    categoryCode: product.categoryCode,
    alongMm: widthFront ? width : length,
    depthMm: widthFront ? length : width,
    heightMm: product.heightMm ?? 0,
    mountMm: positive(product.mountingHeightMm) ? product.mountingHeightMm : 0,
    x: 0,
    z: 0,
    rotation: 0,
    wall: null,
  };
}

function sideways(rotation: Rotation): boolean {
  return rotation === 90 || rotation === 270;
}

export function boxOf(item: PlacedItem): Box3 {
  const sx = sideways(item.rotation) ? item.depthMm : item.alongMm;
  const sz = sideways(item.rotation) ? item.alongMm : item.depthMm;
  return {
    minX: item.x - sx / 2,
    maxX: item.x + sx / 2,
    minZ: item.z - sz / 2,
    maxZ: item.z + sz / 2,
    minY: item.mountMm,
    maxY: item.mountMm + item.heightMm,
  };
}

function overlaps(a: Box3, b: Box3): boolean {
  return (
    a.minX < b.maxX - EPS &&
    b.minX < a.maxX - EPS &&
    a.minZ < b.maxZ - EPS &&
    b.minZ < a.maxZ - EPS &&
    a.minY < b.maxY - EPS &&
    b.minY < a.maxY - EPS
  );
}

export function wallLength(room: RoomSize, wall: Wall): number {
  return wall === 'north' || wall === 'south' ? room.widthMm : room.lengthMm;
}

function clamp(value: number, low: number, high: number): number {
  if (high < low) return (low + high) / 2;
  return Math.min(Math.max(value, low), high);
}

/** The space an opening keeps clear: the door swing on the floor, the window glass on the wall. */
export function openingZone(room: RoomSize, opening: Opening): Box3 {
  const half = opening.widthMm / 2;
  const depth = opening.kind === 'door' ? opening.widthMm : 60;
  const minY = opening.kind === 'door' ? 0 : WINDOW_SILL_MM;
  const maxY = opening.kind === 'door' ? DOOR_HEIGHT_MM : WINDOW_TOP_MM;
  const a0 = opening.centreMm - half;
  const a1 = opening.centreMm + half;
  switch (opening.wall) {
    case 'north':
      return { minX: a0, maxX: a1, minZ: 0, maxZ: depth, minY, maxY };
    case 'south':
      return { minX: a0, maxX: a1, minZ: room.lengthMm - depth, maxZ: room.lengthMm, minY, maxY };
    case 'west':
      return { minX: 0, maxX: depth, minZ: a0, maxZ: a1, minY, maxY };
    case 'east':
      return { minX: room.widthMm - depth, maxX: room.widthMm, minZ: a0, maxZ: a1, minY, maxY };
  }
}

function insideRoom(room: RoomSize, box: Box3): boolean {
  return (
    box.minX >= -EPS &&
    box.minZ >= -EPS &&
    box.maxX <= room.widthMm + EPS &&
    box.maxZ <= room.lengthMm + EPS &&
    box.maxY <= room.heightMm + EPS
  );
}

/** True when the item may stand where it is: inside, clear of every other item and every opening. */
export function fits(design: Design, item: PlacedItem): boolean {
  const box = boxOf(item);
  if (!insideRoom(design.room, box)) return false;
  for (const opening of design.openings) if (overlaps(box, openingZone(design.room, opening))) return false;
  for (const other of design.items) if (other.id !== item.id && overlaps(box, boxOf(other))) return false;
  return true;
}

/** The item with its back flush against `wall`, centred at `along` (kept inside the wall). */
export function againstWall(room: RoomSize, item: PlacedItem, wall: Wall, along: number): PlacedItem {
  const half = item.alongMm / 2;
  const a = clamp(along, half, wallLength(room, wall) - half);
  const d = item.depthMm / 2;
  const rotation = WALL_ROTATION[wall];
  switch (wall) {
    case 'north':
      return { ...item, rotation, wall, x: a, z: d };
    case 'south':
      return { ...item, rotation, wall, x: a, z: room.lengthMm - d };
    case 'west':
      return { ...item, rotation, wall, x: d, z: a };
    case 'east':
      return { ...item, rotation, wall, x: room.widthMm - d, z: a };
  }
}

export function alongOf(wall: Wall, point: Point): number {
  return wall === 'north' || wall === 'south' ? point.x : point.z;
}

function distanceToWall(room: RoomSize, wall: Wall, point: Point): number {
  switch (wall) {
    case 'north':
      return point.z;
    case 'south':
      return room.lengthMm - point.z;
    case 'west':
      return point.x;
    case 'east':
      return room.widthMm - point.x;
  }
}

function nearestWall(room: RoomSize, point: Point): Wall {
  let best: Wall = 'north';
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const wall of WALLS) {
    const distance = distanceToWall(room, wall, point);
    if (distance < bestDistance) {
      best = wall;
      bestDistance = distance;
    }
  }
  return best;
}

/** Where the item lands for a drag target: on a wall when mounted or close to one, else free on the floor. */
export function landingFor(room: RoomSize, item: PlacedItem, target: Point): PlacedItem {
  if (item.mountMm > 0) {
    const wall = nearestWall(room, target);
    return againstWall(room, item, wall, alongOf(wall, target));
  }
  const free: PlacedItem = { ...item, wall: null, x: target.x, z: target.z };
  const box = boxOf(free);
  const sx = box.maxX - box.minX;
  const sz = box.maxZ - box.minZ;
  free.x = clamp(target.x, sx / 2, room.widthMm - sx / 2);
  free.z = clamp(target.z, sz / 2, room.lengthMm - sz / 2);
  const clamped = boxOf(free);
  const gaps: Record<Wall, number> = {
    north: clamped.minZ,
    south: room.lengthMm - clamped.maxZ,
    west: clamped.minX,
    east: room.widthMm - clamped.maxX,
  };
  let snapWall: Wall | null = null;
  let snapGap = SNAP_MM;
  for (const wall of WALLS) {
    const gap = gaps[wall];
    const better = gap < snapGap - EPS || (Math.abs(gap - snapGap) <= EPS && WALL_ROTATION[wall] === item.rotation);
    if (gap <= SNAP_MM && better) {
      snapWall = wall;
      snapGap = gap;
    }
  }
  if (snapWall === null) return free;
  return againstWall(room, item, snapWall, alongOf(snapWall, target));
}

function replaceItem(design: Design, next: PlacedItem): Design {
  return { ...design, items: design.items.map((item) => (item.id === next.id ? next : item)) };
}

/**
 * The first spot with the item's back to a wall (north, west, east, south, each from its start), or null.
 * `accept` can turn down a spot that fits (the layout suggestion keeps a mirror off floor items).
 */
export function wallSpot(
  design: Design,
  item: PlacedItem,
  accept: (candidate: PlacedItem) => boolean = () => true,
): PlacedItem | null {
  const probe: Design = { ...design, items: design.items.filter((other) => other.id !== item.id) };
  for (const wall of WALLS) {
    const length = wallLength(design.room, wall);
    for (let along = item.alongMm / 2; along <= length - item.alongMm / 2 + EPS; along += SEARCH_STEP_MM) {
      const candidate = againstWall(design.room, item, wall, along);
      if (fits(probe, candidate) && accept(candidate)) return candidate;
    }
  }
  return null;
}

/** A free spot for a new item: along each wall from its start, then anywhere on the floor. */
export function findFreeSpot(design: Design, item: PlacedItem): PlacedItem | null {
  const probe: Design = { ...design, items: design.items.filter((other) => other.id !== item.id) };
  const onWall = wallSpot(probe, item);
  if (onWall) return onWall;
  if (item.mountMm > 0) return null;
  for (const rotation of [0, 90] as Rotation[]) {
    const turned: PlacedItem = { ...item, rotation, wall: null };
    const box = boxOf({ ...turned, x: 0, z: 0 });
    const sx = box.maxX - box.minX;
    const sz = box.maxZ - box.minZ;
    for (let z = sz / 2; z <= design.room.lengthMm - sz / 2 + EPS; z += SEARCH_STEP_MM) {
      for (let x = sx / 2; x <= design.room.widthMm - sx / 2 + EPS; x += SEARCH_STEP_MM) {
        const candidate = { ...turned, x, z };
        if (fits(probe, candidate)) return candidate;
      }
    }
  }
  return null;
}

export interface PlaceResult {
  design: Design;
  /** The new item's id, or null when there was no free spot (nothing changed). */
  placedId: string | null;
}

export function addItem(design: Design, product: ProductShape, id: string): PlaceResult {
  if (!isPlaceable(product)) return { design, placedId: null };
  const spot = findFreeSpot(design, itemFromProduct(product, id));
  if (!spot) return { design, placedId: null };
  return { design: { ...design, items: [...design.items, spot] }, placedId: id };
}

/**
 * Move an item toward `target`. When the target itself is taken, the item
 * stops at the valid place nearest to the target on the way there, so a drag
 * never pushes through another item or out of the room.
 */
export function moveItem(design: Design, id: string, target: Point): Design {
  const item = design.items.find((candidate) => candidate.id === id);
  if (!item) return design;
  const steps = 24;
  for (let i = 0; i <= steps; i++) {
    const t = 1 - i / steps;
    const point = { x: item.x + (target.x - item.x) * t, z: item.z + (target.z - item.z) * t };
    const landed = landingFor(design.room, item, point);
    if (fits(design, landed)) return replaceItem(design, landed);
  }
  return design;
}

export interface ChangeResult {
  design: Design;
  ok: boolean;
}

/**
 * Whether Turn means anything for this item. An item against a wall already
 * faces the room (its wall sets its rotation), so only an item standing free
 * on the floor can turn.
 */
export function canTurn(item: PlacedItem): boolean {
  return item.wall === null && item.mountMm === 0;
}

/** A quarter turn in place for a free-standing item; refused (nothing changes) when it would not fit. */
export function turnItem(design: Design, id: string): ChangeResult {
  const item = design.items.find((candidate) => candidate.id === id);
  if (!item || !canTurn(item)) return { design, ok: false };
  const turned: PlacedItem = { ...item, rotation: ((item.rotation + 90) % 360) as Rotation };
  if (!fits(design, turned)) return { design, ok: false };
  return { design: replaceItem(design, turned), ok: true };
}

/** Another product in the same place; else the nearest free spot; refused when none. */
export function swapItem(design: Design, id: string, product: ProductShape): ChangeResult {
  const item = design.items.find((candidate) => candidate.id === id);
  if (!item || !isPlaceable(product)) return { design, ok: false };
  const fresh = itemFromProduct(product, id);
  let next: PlacedItem;
  if (item.wall) {
    next = againstWall(design.room, fresh, item.wall, alongOf(item.wall, item));
  } else if (fresh.mountMm > 0) {
    const wall = nearestWall(design.room, item);
    next = againstWall(design.room, fresh, wall, alongOf(wall, item));
  } else {
    next = landingFor(design.room, { ...fresh, rotation: item.rotation }, item);
  }
  if (!fits(design, next)) {
    const spot = findFreeSpot(design, fresh);
    if (!spot) return { design, ok: false };
    next = spot;
  }
  return { design: replaceItem(design, next), ok: true };
}

export function removeItem(design: Design, id: string): Design {
  return { ...design, items: design.items.filter((item) => item.id !== id) };
}

function openingAt(room: RoomSize, kind: OpeningKind, wall: Wall, centreMm: number): Opening {
  const widthMm = kind === 'door' ? DOOR_WIDTH_MM : WINDOW_WIDTH_MM;
  const length = wallLength(room, wall);
  return { kind, wall, widthMm, centreMm: clamp(centreMm, widthMm / 2, length - widthMm / 2) };
}

/** False when the door or window there would cover an item already in the room. */
export function openingFits(design: Design, kind: OpeningKind, wall: Wall, centreMm: number): boolean {
  const zone = openingZone(design.room, openingAt(design.room, kind, wall, centreMm));
  return design.items.every((item) => !overlaps(boxOf(item), zone));
}

/**
 * Put the door or the window on a wall (one of each; placing again moves it).
 * Refused (nothing changes) when it would cover an item: furniture is never moved silently.
 */
export function placeOpening(design: Design, kind: OpeningKind, wall: Wall, centreMm: number): Design {
  if (!openingFits(design, kind, wall, centreMm)) return design;
  const opening = openingAt(design.room, kind, wall, centreMm);
  return { ...design, openings: [...design.openings.filter((o) => o.kind !== kind), opening] };
}

/** A new room size: openings stay on their wall, items are re-seated, and the ones that no longer fit are taken out. */
export function resizeRoom(design: Design, widthMm: number, lengthMm: number): Design {
  const room: RoomSize = { ...design.room, widthMm, lengthMm };
  const openings = design.openings.map((opening) => {
    const length = wallLength(room, opening.wall);
    return { ...opening, centreMm: clamp(opening.centreMm, opening.widthMm / 2, length - opening.widthMm / 2) };
  });
  let next: Design = { room, openings, items: [] };
  for (const item of design.items) {
    const seated = item.wall ? againstWall(room, item, item.wall, alongOf(item.wall, item)) : landingFor(room, item, item);
    if (fits(next, seated)) next = { ...next, items: [...next.items, seated] };
  }
  return next;
}
