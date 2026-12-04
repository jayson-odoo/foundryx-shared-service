import { beforeEach, describe, expect, it } from 'vitest';
import { emptyDesign } from './room';
import { loadDesign, saveDesign } from './storage';

describe('planner design in the browser', () => {
  beforeEach(() => window.localStorage.clear());

  it('survives a reload per company', () => {
    const design = { ...emptyDesign(), room: { widthMm: 3000, lengthMm: 2000, heightMm: 2600 } };
    saveDesign('acme', design);
    expect(loadDesign('acme')?.room.widthMm).toBe(3000);
    expect(loadDesign('other')).toBeNull();
  });

  it('ignores a broken value', () => {
    window.localStorage.setItem('planner3d.public.design.acme', '{not json');
    expect(loadDesign('acme')).toBeNull();
    window.localStorage.setItem('planner3d.public.design.acme', '{"room":1}');
    expect(loadDesign('acme')).toBeNull();
  });
});

describe('stored design is untrusted', () => {
  it('drops odd entries instead of breaking the page', async () => {
    const { readDesign } = await import('./storage');
    const good = { id: 'a', code: 'C', categoryCode: 'c', alongMm: 600, depthMm: 400, heightMm: 800, mountMm: 0, x: 300, z: 200, rotation: 0, wall: 'north' };
    const d = readDesign({
      room: { widthMm: 2000, lengthMm: 2000 },
      openings: [null, { kind: 'door', wall: 'roof', centreMm: 1, widthMm: 800 }, { kind: 'window', wall: 'east', centreMm: 1000, widthMm: 600 }],
      items: [null, 5, { ...good, rotation: 45 }, { ...good, id: 'b', x: Infinity }, good, { ...good, id: 'c' }],
    });
    expect(d?.openings.map((o) => o.kind)).toEqual(['window']);
    expect(d?.items.map((i) => i.id)).toEqual(['a']); // 'c' overlaps 'a'
    expect(readDesign({ room: { widthMm: 99999, lengthMm: 2000 }, openings: [], items: [] })).toBeNull();
    expect(readDesign({ room: { widthMm: 2000, lengthMm: 2000 }, openings: [], items: [], __proto__: { x: 1 } })?.items).toEqual([]);
  });
});

describe('edit key (slice 3)', () => {
  it('keeps only the design id and token, for this tab only, and rejects odd copies', async () => {
    const { loadEditKey, storeEditKey } = await import('./storage');
    window.sessionStorage.clear();
    expect(loadEditKey('acme')).toBeNull();
    storeEditKey('acme', { designId: 'dsn_a', editToken: 't' });
    expect(loadEditKey('acme')).toEqual({ designId: 'dsn_a', editToken: 't' });
    expect(window.localStorage.getItem('planner3d.public.saved.acme')).toBeNull();
    expect(window.sessionStorage.getItem('planner3d.public.saved.acme')).toBe('{"designId":"dsn_a","editToken":"t"}');
    window.sessionStorage.setItem('planner3d.public.saved.acme', '{"designId":"x","editToken":"t"}');
    expect(loadEditKey('acme')).toBeNull();
  });
});
