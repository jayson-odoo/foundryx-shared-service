/**
 * Pure helpers for the Save captures (PLANNER-3D-PUB-S5, S5-AC-30): the three views, the
 * capture size, one flat mask colour per product line and the mask read-back. The WebGL
 * drawing itself lives in `planner-scene.tsx`; everything here is testable without WebGL.
 */
import type { PlannerCaptureView, PlannerViewCapture } from '@/types/planner3d-public';
import type { Design, RoomSize } from './room';
import { designLines } from './save';

export const CAPTURE_VIEWS: readonly PlannerCaptureView[] = ['hero', 'top', 'current'];

/** The server refuses a capture whose long side is over this. */
export const MAX_CAPTURE_SIDE = 1536;

/** The capture size: the canvas aspect with the long side at `max`. */
export function fitCaptureSize(width: number, height: number, max = MAX_CAPTURE_SIDE): { width: number; height: number } {
  if (!(width > 0) || !(height > 0)) return { width: max, height: max };
  const scale = max / Math.max(width, height);
  return {
    width: Math.max(1, Math.min(max, Math.round(width * scale))),
    height: Math.max(1, Math.min(max, Math.round(height * scale))),
  };
}

/** A distinct `#ff` + 4 hex digits colour per line index (odd multiplier = no repeats below 65536). */
export function lineColour(index: number): string {
  const value = (index * 40503 + 4660) & 0xffff;
  return `#ff${value.toString(16).padStart(4, '0')}`;
}

export interface MaskLine {
  lineId: string;
  productCode: string;
  colour: string;
}

/** One mask colour per Save line (product code); `lineId` = the first item of that code. */
export function maskLines(design: Design): MaskLine[] {
  return designLines(design).map((line, index) => ({
    lineId: line.lineId,
    productCode: line.productCode,
    colour: lineColour(index),
  }));
}

/** Every item's mask colour: all items of one code share their line's colour. */
export function colourByItem(design: Design): Map<string, string> {
  const byCode = new Map(maskLines(design).map((l) => [l.productCode, l.colour]));
  const out = new Map<string, string>();
  for (const item of design.items) {
    const colour = byCode.get(item.code);
    if (colour) out.set(item.id, colour);
  }
  return out;
}

export function hexToRgb(hex: string): [number, number, number] {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as [number, number, number];
}

/**
 * Reads an RGBA mask: returns `{lineId: colour}` for the lines that have at least one pixel,
 * and turns any pixel that is neither black nor a line colour to black (in place), so the
 * server never sees a stray colour.
 */
export function readMask(pixels: Uint8Array | Uint8ClampedArray, lines: MaskLine[]): Record<string, string> {
  const byValue = new Map<number, MaskLine>();
  for (const line of lines) {
    const [r, g, b] = hexToRgb(line.colour);
    byValue.set((r << 16) | (g << 8) | b, line);
  }
  const present = new Set<MaskLine>();
  for (let i = 0; i < pixels.length; i += 4) {
    const value = (pixels[i] << 16) | (pixels[i + 1] << 8) | pixels[i + 2];
    pixels[i + 3] = 255;
    if (value === 0) continue;
    const line = byValue.get(value);
    if (line) {
      present.add(line);
    } else {
      pixels[i] = 0;
      pixels[i + 1] = 0;
      pixels[i + 2] = 0;
    }
  }
  const out: Record<string, string> = {};
  for (const line of lines) if (present.has(line)) out[line.lineId] = line.colour;
  return out;
}

/** WebGL reads rows bottom-up; images are top-down. */
export function flipRows(
  pixels: Uint8Array | Uint8ClampedArray,
  width: number,
  height: number,
): Uint8ClampedArray<ArrayBuffer> {
  const row = width * 4;
  const out = new Uint8ClampedArray(pixels.length);
  for (let y = 0; y < height; y += 1) {
    out.set(pixels.subarray((height - 1 - y) * row, (height - y) * row), y * row);
  }
  return out;
}

export interface CaptureCamera {
  position: [number, number, number];
  target: [number, number, number];
  up: [number, number, number];
}

/** The fixed overview: from the south-east corner, above head height, at the room centre. */
export function heroView(room: RoomSize): CaptureCamera {
  const w = room.widthMm / 1000;
  const l = room.lengthMm / 1000;
  const span = Math.max(w, l);
  return {
    position: [w + span * 0.3, Math.max(2.1, room.heightMm / 1000) + span * 0.35, l + span * 0.3],
    target: [w / 2, 0.5, l / 2],
    up: [0, 1, 0],
  };
}

/** Straight down on the room centre, high enough for the whole floor; north at the top. */
export function topView(room: RoomSize, verticalFovDeg: number, aspect: number): CaptureCamera {
  const w = room.widthMm / 1000;
  const l = room.lengthMm / 1000;
  const tanHalf = Math.tan((verticalFovDeg * Math.PI) / 360);
  const margin = 1.1;
  const height = Math.max((l / 2) * margin, (w / 2 / aspect) * margin) / tanHalf;
  return { position: [w / 2, height, l / 2], target: [w / 2, 0, l / 2], up: [0, 0, -1] };
}

/** The phrases of a render prompt: split on commas, trimmed, empties dropped. */
export function splitPhrases(text: string): string[] {
  return text
    .split(',')
    .map((p) => p.trim())
    .filter((p) => p.length > 0);
}

/** The scene's capture function (owned by `planner-scene.tsx`): all three views, or throws. */
export type SceneCapture = (design: Design) => Promise<PlannerViewCapture[]>;
