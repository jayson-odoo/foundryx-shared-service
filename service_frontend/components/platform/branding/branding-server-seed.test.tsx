/**
 * #520 - the server's branding reaches every reader by context: same HTML on
 * the first client render, one value per request, and an edit still wins.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import { hydrateRoot } from 'react-dom/client';
import { renderToString } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PublicBranding } from '@/types/branding';

// Plain functions, not `vi.fn()`: see branding-request-failure.test.tsx.
const api = vi.hoisted(() => ({
  calls: 0,
  answer: (): Promise<unknown> => new Promise(() => {}),
}));
vi.mock('@/services/branding-service', () => ({
  brandingService: {
    publicBranding: () => {
      api.calls += 1;
      return api.answer();
    },
  },
}));
vi.mock('next-themes', () => ({
  useTheme: () => ({ resolvedTheme: 'light' }),
}));
vi.mock('@/providers/settings-provider', () => ({
  useSettings: () => ({
    settings: {
      container: 'fluid',
      layouts: { demo1: { sidebarCollapse: false } },
    },
    storeOption: () => {},
  }),
}));

const NONE: PublicBranding = {
  isBranded: false,
  tenantName: null,
  appName: null,
  slogan: null,
  logoUrl: null,
  faviconUrl: null,
  illustrationUrl: null,
  tokens: null,
  version: 0,
};
const ACME: PublicBranding = {
  ...NONE,
  isBranded: true,
  tenantName: 'Acme Trading',
  logoUrl: 'http://acme.test/logo.png',
  version: 1,
};
const GLOBEX: PublicBranding = {
  ...NONE,
  isBranded: true,
  tenantName: 'Globex',
  version: 1,
};

beforeEach(() => {
  vi.resetModules();
  api.calls = 0;
  api.answer = () => Promise.reject(new Error('network unavailable'));
});

const settle = () =>
  act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));

/** The signed-in shell's branding readers under the root provider. */
async function signedInShell() {
  const { BrandingProvider } = await import('@/providers/branding-provider');
  const { ScreenLoader } = await import('@/components/common/screen-loader');
  const { SidebarHeader } =
    await import('@/app/components/layouts/demo1/components/sidebar-header');
  const { Footer } =
    await import('@/app/components/layouts/demo1/components/footer');
  function Shell({ server }: { server: PublicBranding | null }) {
    return (
      <BrandingProvider initialBranding={server}>
        <ScreenLoader />
        <SidebarHeader />
        <Footer />
      </BrandingProvider>
    );
  }
  return Shell;
}

describe('#520 - first client render equals the server render', () => {
  it.each([
    ['with a tenant logo', ACME],
    ['with a tenant name only', GLOBEX],
    ['without server branding', null],
  ])('%s', async (_label, server) => {
    const Shell = await signedInShell();
    const container = document.createElement('div');
    container.innerHTML = renderToString(<Shell server={server} />);
    document.body.appendChild(container);

    const errors: unknown[] = [];
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation((...args) => errors.push(args));
    let root!: ReturnType<typeof hydrateRoot>;
    await act(async () => {
      root = hydrateRoot(container, <Shell server={server} />, {
        onRecoverableError: (error) => errors.push(error),
      });
    });
    await settle();

    expect(errors).toEqual([]);
    consoleError.mockRestore();
    act(() => root.unmount());
    container.remove();
  });
});

describe('#520 - the server branding stays per request', () => {
  it('one request never shows another request its tenant', async () => {
    const Shell = await signedInShell();

    expect(renderToString(<Shell server={ACME} />)).toContain('acme.test');
    const globex = renderToString(<Shell server={GLOBEX} />);
    expect(globex).toContain('Globex');
    expect(globex).not.toContain('acme.test');
    const none = renderToString(<Shell server={null} />);
    expect(none).not.toContain('Globex');
    expect(none).not.toContain('acme.test');
  });

  it('a page that had server branding leaves nothing in the store', async () => {
    const Shell = await signedInShell();
    const first = render(<Shell server={ACME} />);
    await settle();
    first.unmount();

    render(<Shell server={null} />);
    await settle();

    expect(screen.queryByAltText('Acme Trading')).not.toBeInTheDocument();
    expect(screen.getAllByRole('img', { name: 'Foundryx' })).not.toHaveLength(
      0,
    );
  });
});

describe('#520 - an own-tenant edit wins over the server branding', () => {
  async function editTo(answer: PublicBranding) {
    const Shell = await signedInShell();
    api.answer = () => Promise.resolve(ACME);
    const view = render(<Shell server={ACME} />);
    await waitFor(() => expect(api.calls).toBeGreaterThan(0));
    await settle();

    api.answer = () => Promise.resolve(answer);
    const { refreshTenantBranding } = await import('@/hooks/use-branding');
    await act(() => refreshTenantBranding());
    return view.container;
  }

  it('that removes the logo', async () => {
    const container = await editTo({ ...ACME, logoUrl: null });

    expect(container.querySelector('img[src*="acme.test"]')).toBeNull();
    expect(screen.getAllByText('Acme Trading')).not.toHaveLength(0);
  });

  it('that removes the branding', async () => {
    const container = await editTo(NONE);

    expect(container.querySelector('img[src*="acme.test"]')).toBeNull();
    expect(screen.queryByText(/Acme Trading/)).not.toBeInTheDocument();
    expect(screen.getAllByRole('img', { name: 'Foundryx' })).not.toHaveLength(
      0,
    );
  });
});
