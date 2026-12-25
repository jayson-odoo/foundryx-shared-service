/**
 * Lane L-D after #253: a Remove committed from the right-click / long-press row
 * menu (which reloads only the list) must also tell the Delivery page, whose
 * Push / Pull only state is built from the receivers it holds.
 */
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakeAdapter, fakeReceivers, inLeadCapture } from '../testing';
import { useReceiverList } from './use-receiver-list';

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));

const wrapper = inLeadCapture(fakeAdapter({ receivers: fakeReceivers() }));

afterEach(() => vi.restoreAllMocks());

const urlWidth = (phone: boolean) => {
  vi.spyOn(window, 'matchMedia').mockImplementation(
    (query) =>
      ({ matches: phone && query === '(max-width: 639px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as MediaQueryList,
  );
  const { result } = renderHook(() => useReceiverList(vi.fn(), vi.fn(), 0), { wrapper });
  return result.current.columns.find((c) => c.id === 'url')?.size;
};

describe('useReceiverList', () => {
  it('a committed grace-window action refreshes the page state', () => {
    const onChanged = vi.fn();
    const { result } = renderHook(() => useReceiverList(vi.fn(), onChanged), { wrapper });
    expect(result.current.onDeferredCommitted).toBeTypeOf('function');
    result.current.onDeferredCommitted?.(['r1']);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('a new refresh key gives the list a new fetcher (it refetches, keeping its query)', () => {
    const onCreate = vi.fn();
    const onChanged = vi.fn();
    const { result, rerender } = renderHook(({ k }) => useReceiverList(onCreate, onChanged, k), {
      initialProps: { k: 0 },
      wrapper,
    });
    const first = result.current.fetcher;
    rerender({ k: 0 });
    expect(result.current.fetcher).toBe(first);
    rerender({ k: 1 });
    expect(result.current.fetcher).not.toBe(first);
  });

  // The first column stays in view on a phone: a 341 px table must still show a whole time (up to 155 px) and the row menu (60 px).
  it('leaves room for a whole time next to the URL on a phone', () => {
    expect(341 - 60 - (urlWidth(true) ?? 341)).toBeGreaterThanOrEqual(155);
  });

  it('keeps the wide URL column on a desktop', () => {
    expect(urlWidth(false)).toBe(270);
  });
});
