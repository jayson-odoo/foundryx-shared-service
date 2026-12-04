/**
 * The design lives in this browser only (slice 1 has no Save, UAC AC-15). One
 * key per company link; a broken or blocked storage never breaks the page.
 */
import { ROOM_HEIGHT_MM, type Design } from './room';

const PREFIX = 'planner3d.public.design.';

function isDesign(value: unknown): value is Design {
  if (!value || typeof value !== 'object') return false;
  const d = value as Partial<Design>;
  return (
    !!d.room &&
    typeof d.room.widthMm === 'number' &&
    typeof d.room.lengthMm === 'number' &&
    Array.isArray(d.openings) &&
    Array.isArray(d.items)
  );
}

export function loadDesign(company: string): Design | null {
  try {
    const raw = window.localStorage.getItem(PREFIX + company);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!isDesign(parsed)) return null;
    return { ...parsed, room: { ...parsed.room, heightMm: ROOM_HEIGHT_MM } };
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
