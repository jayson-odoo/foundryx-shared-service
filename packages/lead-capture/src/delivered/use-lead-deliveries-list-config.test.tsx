/**
 * On a phone the first column and the row menu stay in view; a whole date and
 * time must fit between the two (the same rule as `phone-first-column.test.tsx`).
 */
import { renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { fakeAdapter, inLeadCapture } from '../testing';
import { useLeadDeliveriesListConfig } from './use-lead-deliveries-list-config';

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));

afterEach(() => vi.restoreAllMocks());

const wrapper = inLeadCapture(fakeAdapter({ allSources: async () => [] }));

function config(phone: boolean) {
  vi.spyOn(window, 'matchMedia').mockImplementation(
    (query) =>
      ({ matches: phone && query === '(max-width: 639px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as MediaQueryList,
  );
  return renderHook(() => useLeadDeliveriesListConfig(), { wrapper }).result.current;
}

it('leaves room for a whole time beside the name on a phone', () => {
  const [first] = config(true).columns;
  expect(first.id).toBe('name');
  expect(341 - 60 - (first.size ?? 341)).toBeGreaterThanOrEqual(155);
});

it('keeps the wide name on a desktop, whole times and the row menu at the right edge', () => {
  const { columns, pinRowActions } = config(false);
  const size = (id: string) => columns.find((c) => c.id === id)?.size;
  expect([size('name'), size('receivedAt'), size('lastAttemptAt')]).toEqual([180, 210, 210]);
  expect(pinRowActions).toBe(true);
});
