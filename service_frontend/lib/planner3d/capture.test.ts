import { describe, expect, it } from 'vitest';
import {
  CAPTURE_VIEWS,
  MAX_CAPTURE_SIDE,
  colourByItem,
  fitCaptureSize,
  flipRows,
  heroView,
  lineColour,
  maskLines,
  readMask,
  splitPhrases,
  topView,
} from './capture';
import type { Design, PlacedItem } from './room';

function item(id: string, code: string): PlacedItem {
  return { id, code } as PlacedItem;
}

const design: Design = {
  room: { widthMm: 2400, lengthMm: 1800, heightMm: 2600 },
  openings: [],
  items: [item('a1', 'P1'), item('b1', 'P2'), item('a2', 'P1')],
};

describe('capture views and sizes', () => {
  it('draws hero, top and current', () => {
    expect(CAPTURE_VIEWS).toEqual(['hero', 'top', 'current']);
  });

  it('fits the long side to 1536 and keeps the aspect', () => {
    expect(fitCaptureSize(1200, 800)).toEqual({ width: 1536, height: 1024 });
    expect(fitCaptureSize(375, 500)).toEqual({ width: 1152, height: 1536 });
    expect(fitCaptureSize(3000, 1000)).toEqual({ width: 1536, height: 512 });
    const odd = fitCaptureSize(1, 1);
    expect(Math.max(odd.width, odd.height)).toBe(MAX_CAPTURE_SIDE);
    expect(fitCaptureSize(0, 0)).toEqual({ width: MAX_CAPTURE_SIDE, height: MAX_CAPTURE_SIDE });
  });
});

describe('mask colours', () => {
  it('gives distinct #rrggbb colours with red above 0', () => {
    const seen = new Set<string>();
    for (let i = 0; i < 500; i += 1) {
      const c = lineColour(i);
      expect(c).toMatch(/^#ff[0-9a-f]{4}$/);
      seen.add(c);
    }
    expect(seen.size).toBe(500);
  });

  it('one colour per product code, lineId = the first item of that code', () => {
    const lines = maskLines(design);
    expect(lines.map((l) => [l.lineId, l.productCode])).toEqual([
      ['a1', 'P1'],
      ['b1', 'P2'],
    ]);
    const byItem = colourByItem(design);
    expect(byItem.get('a1')).toBe(lines[0].colour);
    expect(byItem.get('a2')).toBe(lines[0].colour);
    expect(byItem.get('b1')).toBe(lines[1].colour);
  });

  it('lists only the lines with pixels and blackens anything else', () => {
    const lines = maskLines(design);
    const rgb = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const [r, g, b] = rgb(lines[0].colour);
    // 4 pixels: line one, black, a stray blended edge colour, line one again
    const pixels = new Uint8ClampedArray([r, g, b, 255, 0, 0, 0, 255, 12, 40, 7, 255, r, g, b, 255]);
    const read = readMask(pixels, lines);
    expect(read).toEqual({ [lines[0].lineId]: lines[0].colour });
    expect(Array.from(pixels.slice(8, 12))).toEqual([0, 0, 0, 255]);
    expect(Array.from(pixels.slice(0, 4))).toEqual([r, g, b, 255]);
  });
});

describe('pixel rows and cameras', () => {
  it('flips rows bottom-up to top-down', () => {
    const px = new Uint8Array([1, 1, 1, 1, 2, 2, 2, 2]);
    expect(Array.from(flipRows(px, 1, 2))).toEqual([2, 2, 2, 2, 1, 1, 1, 1]);
  });

  it('hero looks at the room centre from the south-east, above head height', () => {
    const v = heroView(design.room);
    expect(v.position[0]).toBeGreaterThan(2.4);
    expect(v.position[2]).toBeGreaterThan(1.8);
    expect(v.position[1]).toBeGreaterThan(1.9);
    expect(v.target[0]).toBeCloseTo(1.2);
    expect(v.target[2]).toBeCloseTo(0.9);
  });

  it('top looks straight down on the room centre with the whole room in view', () => {
    const v = topView(design.room, 45, 1.5);
    expect(v.position[0]).toBeCloseTo(1.2);
    expect(v.position[2]).toBeCloseTo(0.9);
    expect(v.target).toEqual([1.2, 0, 0.9]);
    const half = Math.tan((45 * Math.PI) / 360) * v.position[1];
    expect(half).toBeGreaterThanOrEqual(0.9);
    expect(half * 1.5).toBeGreaterThanOrEqual(1.2);
  });
});

describe('prompt phrases', () => {
  it('splits on commas, trims and drops empties', () => {
    expect(splitPhrases(' warmer lighting, grey stone walls ,, ')).toEqual(['warmer lighting', 'grey stone walls']);
    expect(splitPhrases('')).toEqual([]);
  });
});
