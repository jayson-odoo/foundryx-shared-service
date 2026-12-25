import { act, render } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import type { ResourceListConfig } from '@/components/platform/resource-list';
import DocumentTypesPage from './page';

const { push, seen } = vi.hoisted(() => ({
  push: vi.fn(),
  seen: { config: null as unknown },
}));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/documents/types',
}));
vi.mock('@/components/common/require-permission', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('@/components/platform/resource-list', () => ({
  ResourceList: ({ config }: { config: unknown }) => {
    seen.config = config;
    return null;
  },
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));

beforeEach(() => window.history.replaceState(null, '', '/documents/types?ctx=abc'));

it('opening the editor keeps the list state in the address (F309)', () => {
  render(<DocumentTypesPage />);
  const config = seen.config as ResourceListConfig<{ id: string }>;
  const edit = config.actions.find((a) => a.id === 'edit');
  act(() => void edit?.run?.([{ id: 't1' }], {} as never));
  expect(push).toHaveBeenCalledWith('/documents/types?edit=t1&ctx=abc');
});
