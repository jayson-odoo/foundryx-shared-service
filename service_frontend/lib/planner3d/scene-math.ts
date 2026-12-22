/**
 * Pure maths behind the planner's 3D view (kept out of the WebGL component so it
 * is unit tested): which walls fade, how detail drops on a slow device, how a
 * model is fitted to its product box, and how a wall is cut around openings.
 */
import type { RoomSize, Wall } from './room';

/** Walls standing between the camera and the room (camera in metres, plan axes). */
export function wallsToFade(room: RoomSize, camera: { x: number; z: number }): Wall[] {
  const w = room.widthMm / 1000;
  const l = room.lengthMm / 1000;
  const out: Wall[] = [];
  if (camera.z < 0) out.push('north');
  if (camera.z > l) out.push('south');
  if (camera.x < 0) out.push('west');
  if (camera.x > w) out.push('east');
  return out;
}

export interface Quality {
  pixelRatio: number;
  shadows: boolean;
}

/** Frames per second below which the view lowers its detail. */
export const LOW_FPS = 40;

export function startQuality(devicePixelRatio: number): Quality {
  return { pixelRatio: Math.min(Math.max(devicePixelRatio, 1), 2), shadows: true };
}

/** One step down when the frame rate is low; unchanged otherwise or at the floor. */
export function nextQuality(quality: Quality, fps: number): Quality {
  if (fps >= LOW_FPS) return quality;
  if (quality.pixelRatio > 1) return { ...quality, pixelRatio: 1 };
  if (quality.shadows) return { ...quality, shadows: false };
  if (quality.pixelRatio > 0.75) return { ...quality, pixelRatio: 0.75 };
  return quality;
}

export interface Size3 {
  x: number;
  y: number;
  z: number;
}

/** Per-axis scale that makes a model of `native` size fill the product box (metres). */
export function fitScale(native: Size3, box: { along: number; height: number; depth: number }): Size3 | null {
  if (!(native.x > 0 && native.y > 0 && native.z > 0)) return null;
  const round = (v: number) => Math.round(v * 1e6) / 1e6;
  return { x: round(box.along / native.x), y: round(box.height / native.y), z: round(box.depth / native.z) };
}

export interface Hole {
  /** Along the wall, mm. */
  from: number;
  to: number;
  /** Height range, mm. */
  bottom: number;
  top: number;
}

export interface WallPart {
  from: number;
  to: number;
  bottom: number;
  top: number;
}

/** Solid rectangles of a wall of `length` x `height` with `holes` cut out (holes never overlap). */
export function wallSegments(length: number, height: number, holes: Hole[]): WallPart[] {
  const sorted = [...holes].sort((a, b) => a.from - b.from);
  const parts: WallPart[] = [];
  let cursor = 0;
  for (const hole of sorted) {
    if (hole.from > cursor) parts.push({ from: cursor, to: hole.from, bottom: 0, top: height });
    if (hole.bottom > 0) parts.push({ from: hole.from, to: hole.to, bottom: 0, top: hole.bottom });
    if (hole.top < height) parts.push({ from: hole.from, to: hole.to, bottom: hole.top, top: height });
    cursor = Math.max(cursor, hole.to);
  }
  if (cursor < length) parts.push({ from: cursor, to: length, bottom: 0, top: height });
  return parts;
}
