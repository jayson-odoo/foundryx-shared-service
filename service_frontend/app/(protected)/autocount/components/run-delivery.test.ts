import { describe, expect, it } from 'vitest';
import { runDeliveryLabel } from './autocount-meta';

// SS-KNOCKOFFS-NULL-KEY 2b - a run whose consumer push partly / fully failed
// never reads as plain "Success". ONE function, used by the Runs list and the
// Activate tab banner; the stored outcome stays SUCCESS.

describe('runDeliveryLabel', () => {
  it('names a partly failed push with its send counts', () => {
    expect(runDeliveryLabel(3, 1)).toEqual({
      label: 'Delivered with errors (1 of 3 sends failed)',
      tone: 'warning',
    });
  });

  it('says Not delivered when every send failed', () => {
    expect(runDeliveryLabel(4, 4)).toEqual({ label: 'Not delivered', tone: 'destructive' });
  });

  it('is null for a clean push, no push, or unknown counts', () => {
    expect(runDeliveryLabel(5, 0)).toBeNull();
    expect(runDeliveryLabel(0, 0)).toBeNull();
    expect(runDeliveryLabel(null, null)).toBeNull();
    expect(runDeliveryLabel(undefined, undefined)).toBeNull();
  });

  it('counts failed sends out of all sends', () => {
    expect(runDeliveryLabel(2, 1)?.label).toBe('Delivered with errors (1 of 2 sends failed)');
  });
});
