import { describe, expect, it } from 'vitest';
import { placeableCategories, toPlannerProduct, type CatalogueProductRow } from './planner-public-service.real';

const ROW: CatalogueProductRow = {
  code: 'WC-1',
  name: 'Wall WC',
  category_code: 'wc',
  category_name: 'Toilets',
  length_mm: 520,
  width_mm: 360,
  height_mm: 400,
  thumbnail_url: null,
  model_url: 'https://files.example.invalid/wc.glb',
  front_side: 'width',
  mounting_height_mm: 400,
  facing_deg: 90,
  list_price: '0.00',
  currency: 'MYR',
};

describe('planner catalogue mapping', () => {
  it('never offers a product without a model or a size', () => {
    expect(toPlannerProduct({ ...ROW, model_url: null })).toBeNull();
    expect(toPlannerProduct({ ...ROW, height_mm: null })).toBeNull();
    expect(toPlannerProduct(ROW)).not.toBeNull();
  });

  it('treats a 0 price as no price', () => {
    expect(toPlannerProduct(ROW)?.listPrice).toBeNull();
    expect(toPlannerProduct({ ...ROW, list_price: '120.00' })?.listPrice).toBe('120.00');
  });

  it('lists only categories that have a product', () => {
    const product = toPlannerProduct(ROW)!;
    const cats = placeableCategories(
      [
        { code: 'wc', name: 'Toilets', parent_code: null, display_order: 1 },
        { code: 'tap', name: 'Taps', parent_code: null, display_order: 2 },
      ],
      [product],
    );
    expect(cats.map((c) => c.code)).toEqual(['wc']);
  });
});
