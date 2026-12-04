import { describe, expect, it } from 'vitest';
import { checkPerson, designLines, roomLines, samePerson } from './save';
import { emptyDesign, type Design } from './room';
import { SAMPLE_PRODUCTS } from '@/services/planner-public-service.mock';

const byCode = new Map(SAMPLE_PRODUCTS.map((p) => [p.code, p]));

function withItems(codes: string[]): Design {
  const d = emptyDesign();
  return {
    ...d,
    items: codes.map((code, i) => ({
      id: `i${i}`,
      code,
      categoryCode: 'x',
      alongMm: 100,
      depthMm: 100,
      heightMm: 100,
      mountMm: 0,
      x: 100 + i * 200,
      z: 100,
      rotation: 0,
      wall: null,
    })),
  };
}

describe('save lines', () => {
  it('one line per product with its quantity, in room order, codes only', () => {
    const lines = designLines(withItems(['SMP-VAN-80', 'SMP-WC-01', 'SMP-VAN-80']));
    expect(lines).toEqual([
      { lineId: 'i0', productCode: 'SMP-VAN-80', quantity: 2, zone: null },
      { lineId: 'i1', productCode: 'SMP-WC-01', quantity: 1, zone: null },
    ]);
  });

  it('priced room lines carry the live price and mark missing products', () => {
    const lines = roomLines(withItems(['SMP-VAN-80', 'GONE-1']), byCode);
    expect(lines[0]).toMatchObject({ code: 'SMP-VAN-80', name: 'Sample basin cabinet 800', amount: '1450.00', available: true });
    expect(lines[1]).toMatchObject({ code: 'GONE-1', name: 'No longer available', amount: null, available: false });
  });
});

describe('save form check', () => {
  const ok = { name: 'Test Person', mobile: '+60 12-000 0000', email: '' };

  it('passes a complete form with the tick', () => {
    expect(checkPerson(ok, true)).toEqual([]);
  });

  it('names every missing or bad field, consent included', () => {
    expect(checkPerson({ name: ' ', mobile: '', email: 'nope' }, false)).toEqual(['name', 'mobile', 'email', 'consent']);
  });

  it('refuses a mobile with letters or too few digits', () => {
    expect(checkPerson({ ...ok, mobile: 'call me' }, true)).toEqual(['mobile']);
    expect(checkPerson({ ...ok, mobile: '12345' }, true)).toEqual(['mobile']);
    expect(checkPerson({ ...ok, mobile: '012-000 0000' }, true)).toEqual([]);
  });
});

describe('samePerson', () => {
  it('ignores spaces and case, not a different mobile', () => {
    const a = { name: 'Test  Person', mobile: '+60 12-000 0000', email: 'A@example.com' };
    expect(samePerson(a, { name: 'test person', mobile: '+60120000000', email: 'a@example.com' })).toBe(true);
    expect(samePerson(a, { ...a, mobile: '+60 12-000 0001' })).toBe(false);
  });
});
