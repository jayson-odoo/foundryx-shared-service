/**
 * On a phone the first column stays in view, and these lists also keep their row
 * menu (60 px) on the screen. The 341 px table must still show a whole date and
 * time (up to 155 px) between the two (F1029, rule L3).
 */
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useEmbedConnectionsListConfig } from '@/app/(protected)/feedback/embed-connections/use-embed-connections-list-config';
import { usePartnerKeyList } from '@/app/(protected)/omnichannel/settings/client-apps/components/use-partner-key-list';
import { useSkillsListConfig } from '@/app/(protected)/settings/ai/components/use-skills-list-config';

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));

afterEach(() => vi.restoreAllMocks());

const PARTNER_KEYS = { clientAppId: 'app-1', clientAppName: 'App', keys: [], onCreate: vi.fn(), onEditOrigins: vi.fn(), onRevoke: vi.fn() };
const LISTS = [
  ['Embed connections', 'connectionId', 200, () => useEmbedConnectionsListConfig([], { onCreate: vi.fn(), onRotate: vi.fn() }).config.columns],
  ['AI skills', 'name', 260, () => useSkillsListConfig().columns],
  ['Partner keys', 'name', 145, () => usePartnerKeyList(PARTNER_KEYS).columns],
] as const;

describe.each(LISTS)('%s', (_list, first, desktop, columns) => {
  const width = (phone: boolean) => {
    vi.spyOn(window, 'matchMedia').mockImplementation(
      (query) =>
        ({ matches: phone && query === '(max-width: 639px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as MediaQueryList,
    );
    const { result } = renderHook(() => columns().map((c) => ({ id: c.id, size: c.size })));
    return result.current.find((c) => c.id === first)?.size;
  };

  it('leaves room for a whole time beside its first column on a phone', () => {
    expect(341 - 60 - (width(true) ?? 341)).toBeGreaterThanOrEqual(155);
  });

  it('keeps the width of its first column on a desktop', () => {
    expect(width(false)).toBe(desktop);
  });
});
