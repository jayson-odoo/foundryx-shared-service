/**
 * The design lives in this browser only (slice 1 has no Save, UAC AC-15). One
 * key per company link; a broken or blocked storage never breaks the page.
 */
import {
  fits,
  ROOM_HEIGHT_MM,
  validRoomSize,
  WALLS,
  type Design,
  type Opening,
  type PlacedItem,
} from './room';

const PREFIX = 'planner3d.public.design.';
const ROTATIONS = [0, 90, 180, 270];

function num(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function isWall(value: unknown): boolean {
  return (
    typeof value === 'string' && (WALLS as readonly string[]).includes(value)
  );
}

function isOpening(value: unknown): value is Opening {
  if (!value || typeof value !== 'object') return false;
  const o = value as Record<string, unknown>;
  return (
    (o.kind === 'door' || o.kind === 'window') &&
    isWall(o.wall) &&
    num(o.centreMm) &&
    num(o.widthMm) &&
    o.widthMm > 0
  );
}

function isItem(value: unknown): value is PlacedItem {
  if (!value || typeof value !== 'object') return false;
  const i = value as Record<string, unknown>;
  return (
    typeof i.id === 'string' &&
    typeof i.code === 'string' &&
    typeof i.categoryCode === 'string' &&
    num(i.alongMm) &&
    i.alongMm > 0 &&
    num(i.depthMm) &&
    i.depthMm > 0 &&
    num(i.heightMm) &&
    i.heightMm > 0 &&
    num(i.mountMm) &&
    i.mountMm >= 0 &&
    num(i.x) &&
    num(i.z) &&
    ROTATIONS.includes(i.rotation as number) &&
    (i.wall === null || isWall(i.wall))
  );
}

/**
 * A stored design read back, or null. The browser copy is untrusted input: every
 * opening and item is checked field by field, an odd entry is dropped, and an item
 * that no longer fits (overlap, door zone, outside the room) is left out, so a
 * tampered or old copy can never break the page.
 */
export function readDesign(value: unknown): Design | null {
  if (!value || typeof value !== 'object') return null;
  const d = value as Record<string, unknown>;
  const room = d.room as Record<string, unknown> | undefined;
  if (!room || !num(room.widthMm) || !num(room.lengthMm)) return null;
  if (!validRoomSize(room.widthMm) || !validRoomSize(room.lengthMm))
    return null;
  if (!Array.isArray(d.openings) || !Array.isArray(d.items)) return null;
  const openings: Opening[] = [];
  for (const kind of ['door', 'window'] as const) {
    const found = d.openings.find(
      (o): o is Opening => isOpening(o) && o.kind === kind,
    );
    if (found)
      openings.push({
        kind,
        wall: found.wall,
        centreMm: found.centreMm,
        widthMm: found.widthMm,
      });
  }
  let design: Design = {
    room: {
      widthMm: room.widthMm,
      lengthMm: room.lengthMm,
      heightMm: ROOM_HEIGHT_MM,
    },
    openings,
    items: [],
  };
  const ids = new Set<string>();
  for (const raw of d.items) {
    if (!isItem(raw) || ids.has(raw.id)) continue;
    const item: PlacedItem = {
      id: raw.id,
      code: raw.code,
      categoryCode: raw.categoryCode,
      alongMm: raw.alongMm,
      depthMm: raw.depthMm,
      heightMm: raw.heightMm,
      mountMm: raw.mountMm,
      x: raw.x,
      z: raw.z,
      rotation: raw.rotation,
      wall: raw.wall,
    };
    if (!fits(design, item)) continue;
    ids.add(item.id);
    design = { ...design, items: [...design.items, item] };
  }
  return design;
}

export function loadDesign(company: string): Design | null {
  try {
    const raw = window.localStorage.getItem(PREFIX + company);
    if (!raw) return null;
    return readDesign(JSON.parse(raw));
  } catch {
    return null;
  }
}

export function saveDesign(company: string, design: Design): void {
  try {
    window.localStorage.setItem(PREFIX + company, JSON.stringify(design));
  } catch {
    // Private window or full storage: the design simply is not kept.
  }
}

/**
 * The edit key of the design this tab saved (PLANNER-3D-PUB-S3): reopening that design's own
 * link keeps the customer's edits in this browser. Kept in sessionStorage (this tab only, gone when it closes), so the next visitor
 * of a shared showroom tablet does not save over an earlier visitor's design. Only the
 * design id and its edit token are kept; the person's details are NEVER written here.
 */
const SAVED_PREFIX = 'planner3d.public.saved.';

export function loadEditKey(company: string): { designId: string; editToken: string } | null {
  try {
    const raw = window.sessionStorage.getItem(SAVED_PREFIX + company);
    if (!raw) return null;
    const value = JSON.parse(raw) as Record<string, unknown>;
    if (typeof value.designId !== 'string' || typeof value.editToken !== 'string') return null;
    if (!value.designId.startsWith('dsn_')) return null;
    return { designId: value.designId, editToken: value.editToken };
  } catch {
    return null;
  }
}

export function storeEditKey(company: string, key: { designId: string; editToken: string }): void {
  try {
    window.sessionStorage.setItem(SAVED_PREFIX + company, JSON.stringify(key));
  } catch {
    // Private window or full storage: the next Save makes a new design.
  }
}
