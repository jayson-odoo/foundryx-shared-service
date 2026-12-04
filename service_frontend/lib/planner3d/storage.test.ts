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
