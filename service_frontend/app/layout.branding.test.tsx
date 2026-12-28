/**
 * #520 - the root layout hands the branding it resolved on the server to
 * `BrandingProvider`, so the signed-in shell has it too.
 */
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { BrandingProvider } from '@/providers/branding-provider';
import RootLayout from './layout';

const ACME = vi.hoisted(() => ({
  isBranded: true,
  tenantName: 'Acme Trading',
  version: 1,
}));

vi.mock('next/font/google', () => ({
  Inter: () => ({ variable: '', className: '' }),
  Poppins: () => ({ variable: '', className: '' }),
}));
vi.mock('next/headers', () => ({
  cookies: async () => ({ get: () => undefined }),
}));
vi.mock('@/lib/branding-ssr', () => ({
  getRequestBranding: async () => ({ slug: 'acme', branding: ACME }),
  themeCssHref: () => '/theme.css',
}));
vi.mock('@/css/styles.css', () => ({}));
vi.mock('@/components/keenicons/assets/styles.css', () => ({}));

function find(node: ReactNode, type: unknown): ReactElement | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, type);
      if (hit) return hit;
    }
    return null;
  }
  if (!isValidElement<{ children?: ReactNode }>(node)) return null;
  return node.type === type ? node : find(node.props.children, type);
}

describe('#520 - root layout', () => {
  it('seeds BrandingProvider with the server branding', async () => {
    const tree = await RootLayout({ children: null });
    const provider = find(tree, BrandingProvider) as ReactElement<{
      initialBranding?: unknown;
    }> | null;

    expect(provider?.props.initialBranding).toEqual(ACME);
  });
});
