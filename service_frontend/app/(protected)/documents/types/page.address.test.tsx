import { act, render } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import type { ResourceListConfig } from '@/components/platform/resource-list';
import DocumentTypesPage from './page';

const { push, seen } = vi.hoisted(() => ({
  // The router shows the new address; the page then renders again.
  push: vi.fn((href: string) => window.history.pushState(null, '', href)),
  seen: { config: null as unknown },
}));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams(window.location.search),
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
// The editor reads its type; this test only follows the address.
vi.mock('@/services/document-service', () => ({
  documentService: { listTypes: vi.fn().mockResolvedValue({ data: [], total: 0, page: 0 }), getType: vi.fn(() => new Promise(() => {})) },
}));
vi.mock('@/components/platform/document-drive/downloads-manager', () => ({
  useDownloads: () => ({ requestExport: vi.fn() }),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));

beforeEach(() => window.history.replaceState(null, '', '/documents/types?ctx=abc'));

it('opening the editor keeps the list state in the address (F309)', () => {
  const { rerender } = render(<DocumentTypesPage />);
  const config = seen.config as ResourceListConfig<{ id: string }>;
  const edit = config.actions.find((a) => a.id === 'edit');
  act(() => void edit?.run?.([{ id: 't1' }], {} as never));
  rerender(<DocumentTypesPage />);
  expect(push).toHaveBeenCalledWith('/documents/types?edit=t1');
  expect(window.location.search).toBe('?edit=t1&ctx=abc');
});
