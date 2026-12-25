import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LeadCaptureRoot } from '../context';
import { fakeAdapter } from '../testing';
import { useReceiverList } from './use-receiver-list';

vi.mock('@/hooks/use-datetime', () => {
  const formats = { formatDmyDateTime: (v: string) => v };
  return { useDatetime: () => formats };
});

const wrapper = ({ children }: { children: ReactNode }) => (
  <LeadCaptureRoot adapter={fakeAdapter({})} access={{ view: true, manage: true }}>
    {children}
  </LeadCaptureRoot>
);

const urlWidth = (phone: boolean) => {
  vi.spyOn(window, 'matchMedia').mockImplementation(
    (query) =>
      ({ matches: phone && query === '(max-width: 639px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as MediaQueryList,
  );
  const { result } = renderHook(() => useReceiverList(vi.fn(), vi.fn(), 0), { wrapper });
  return result.current.columns.find((c) => c.id === 'url')?.size;
};

afterEach(() => vi.restoreAllMocks());

describe('the receiver list', () => {
  // The first column stays in view on a phone: a 341 px table must still show a whole time (up to 155 px) and the row menu (60 px).
  it('leaves room for a whole time next to the URL on a phone', () => {
    expect(341 - 60 - (urlWidth(true) ?? 341)).toBeGreaterThanOrEqual(155);
  });

  it('keeps the wide URL column on a desktop', () => {
    expect(urlWidth(false)).toBe(270);
  });
});
