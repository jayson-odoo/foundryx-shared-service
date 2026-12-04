import { describe, expect, it } from 'vitest';
import { fitScale, nextQuality, startQuality, wallSegments, wallsToFade } from './scene-math';

const ROOM = { widthMm: 2400, lengthMm: 1800, heightMm: 2600 };

describe('walls in front of the camera fade', () => {
  it('fades the wall the camera looks through', () => {
    expect(wallsToFade(ROOM, { x: 1.2, z: -3 })).toEqual(['north']);
    expect(wallsToFade(ROOM, { x: 5, z: 5 }).sort()).toEqual(['east', 'south']);
  });

  it('fades nothing from inside the room', () => {
    expect(wallsToFade(ROOM, { x: 1.2, z: 0.9 })).toEqual([]);
  });
});

describe('detail drops when the frame rate stays low', () => {
  it('lowers the pixel ratio first, then shadows, then pixel ratio again', () => {
    let q = startQuality(2);
    expect(q.shadows).toBe(true);
    q = nextQuality(q, 25);
    expect(q.pixelRatio).toBe(1);
    expect(q.shadows).toBe(true);
    q = nextQuality(q, 25);
    expect(q.shadows).toBe(false);
    q = nextQuality(q, 25);
    expect(q.pixelRatio).toBe(0.75);
    expect(nextQuality(q, 25)).toEqual(q);
  });

  it('keeps the detail at a good frame rate', () => {
    const q = startQuality(2);
    expect(nextQuality(q, 58)).toBe(q);
  });
});

describe('model fit', () => {
  it('scales each axis so the model fills the product box', () => {
    expect(fitScale({ x: 2, y: 1, z: 0.5 }, { along: 0.8, height: 0.85, depth: 0.46 })).toEqual({
      x: 0.4,
      y: 0.85,
      z: 0.92,
    });
  });

  it('refuses an empty model', () => {
    expect(fitScale({ x: 0, y: 1, z: 1 }, { along: 1, height: 1, depth: 1 })).toBeNull();
  });
});

describe('wall with openings', () => {
  it('leaves a gap for the door and a sill and lintel for the window', () => {
    const parts = wallSegments(2400, 2600, [
      { from: 400, to: 1200, bottom: 0, top: 2100 },
      { from: 1600, to: 2200, bottom: 900, top: 2100 },
    ]);
    const area = parts.reduce((sum, p) => sum + (p.to - p.from) * (p.top - p.bottom), 0);
    expect(area).toBe(2400 * 2600 - 800 * 2100 - 600 * 1200);
    for (const p of parts) expect(p.to).toBeGreaterThan(p.from);
  });
});
