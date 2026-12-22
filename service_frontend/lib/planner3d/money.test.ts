import { describe, expect, it } from 'vitest';
import { priceText, totalText } from './money';

describe('planner prices', () => {
  it('shows "-" for no price or 0', () => {
    expect(priceText(null, 'MYR')).toBe('-');
    expect(priceText('0.00', 'MYR')).toBe('-');
    expect(priceText('1450.5', 'MYR')).toBe('MYR 1,450.50');
  });

  it('totals only priced lines', () => {
    expect(totalText([{ amount: '10.10', currency: 'MYR' }, { amount: null, currency: null }, { amount: '0.20', currency: 'MYR' }])).toBe('MYR 10.30');
    expect(totalText([{ amount: null, currency: null }])).toBe('-');
  });
});
