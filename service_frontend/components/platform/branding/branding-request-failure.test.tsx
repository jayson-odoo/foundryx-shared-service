/**
 * #520 - a failed browser branding request must not remove the branding the
 * server rendered. "The request failed" is not "the server says no branding".
 */
import type { ReactNode } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PublicBranding } from '@/types/branding';

// Plain functions, not `vi.fn()`: a spy that returns a rejected promise makes
// vitest 2 report the rejection as a test error even though the store handles it.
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
vi.mock('@/providers/settings-provider', () => ({
  useSettings: () => ({ settings: { container: 'fluid' } }),
}));
vi.mock('next-themes', () => ({
  useTheme: () => ({ resolvedTheme: 'light' }),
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
  slogan: 'Acme moves freight.',
  version: 1,
};
const TAGLINE = 'One platform, every conversation.';

// The store is module-level: every test loads a fresh copy of it.
beforeEach(() => {
  vi.resetModules();
  api.calls = 0;
});

const requestFails = () => Promise.reject(new Error('network unavailable'));

async function requestSettled() {
  await waitFor(() => expect(api.calls).toBeGreaterThan(0));
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
}

async function authPage(initial: PublicBranding | null) {
  const { BrandedLayout } = await import('@/app/(auth)/layouts/branded');
  return render(
    <BrandedLayout initialBranding={initial}>
      <span />
    </BrandedLayout>,
  );
}

async function publicPage(initial: PublicBranding | null) {
  const { PublicBrandedShell } =
    await import('@/app/(public)/public-branded-shell');
  return render(
    <PublicBrandedShell initialBranding={initial}>
      <span />
    </PublicBrandedShell>,
  );
}

async function appShell(initial: PublicBranding | null, child?: ReactNode) {
  const { BrandingProvider } = await import('@/providers/branding-provider');
  const { ScreenLoader } = await import('@/components/common/screen-loader');
  return render(
    <BrandingProvider initialBranding={initial}>
      {child ?? <ScreenLoader />}
    </BrandingProvider>,
  );
}

describe('#520 AC1 - a failed request keeps the server branding', () => {
  beforeEach(() => {
    api.answer = requestFails;
  });

  it('auth pages keep the tenant panel', async () => {
    await authPage(ACME);
    await requestSettled();

    expect(screen.queryByText(TAGLINE)).not.toBeInTheDocument();
    expect(screen.getByText('Acme Trading')).toBeInTheDocument();
    expect(screen.getByText('Acme moves freight.')).toBeInTheDocument();
  });

  it('public pages keep the tenant header', async () => {
    await publicPage(ACME);
    await requestSettled();

    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Acme Trading')).toBeInTheDocument();
  });

  it('signed-in shell logo keeps the tenant', async () => {
    await appShell(ACME);
    await requestSettled();

    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('img', { name: 'Acme Trading' }),
    ).toBeInTheDocument();
  });
});

describe('#520 AC2 - no server branding and a failed request', () => {
  beforeEach(() => {
    api.answer = requestFails;
  });

  it('auth page opens with the default look', async () => {
    await authPage(null);
    await requestSettled();

    expect(screen.getByText(TAGLINE)).toBeInTheDocument();
  });

  it('public page opens with the default look', async () => {
    await publicPage(null);
    await requestSettled();

    expect(screen.getByRole('img', { name: 'Foundryx' })).toBeInTheDocument();
  });
});

describe('#520 AC3 - a later successful request wins', () => {
  async function failThenAnswer(answer: PublicBranding) {
    api.answer = requestFails;
    await authPage(ACME);
    await requestSettled();
    api.answer = () => Promise.resolve(answer);
    const { refreshTenantBranding } = await import('@/hooks/use-branding');
    await act(() => refreshTenantBranding());
  }

  it('with new branding', async () => {
    await failThenAnswer({ ...ACME, tenantName: 'Acme Renamed' });

    expect(screen.getByText('Acme Renamed')).toBeInTheDocument();
  });

  it('with "no branding" from the server', async () => {
    await failThenAnswer(NONE);

    expect(screen.queryByText('Acme Trading')).not.toBeInTheDocument();
    expect(screen.getByText(TAGLINE)).toBeInTheDocument();
  });
});

describe('#520 - a request that always fails does not loop', () => {
  const quiet = () =>
    act(() => new Promise<void>((resolve) => setTimeout(resolve, 300)));

  it('makes one call while the page stays open, one more per later mount', async () => {
    api.answer = requestFails;
    const { useTenantBranding } = await import('@/hooks/use-branding');
    let renders = 0;
    function Reader() {
      useTenantBranding();
      renders += 1;
      return null;
    }
    const page = (late: boolean) => (
      <>
        <Reader />
        <Reader />
        {late && <Reader />}
      </>
    );

    const view = render(page(false));
    await quiet();
    expect(api.calls).toBe(1);
    expect(renders).toBe(2);

    view.rerender(page(true));
    await quiet();
    expect(api.calls).toBe(2);
  });
});

// The readers that wait for `isResolved`, which now stays false after a
// failure: with nothing to show they must look like the default, not wait.
describe('#520 - readers of isResolved after a failed request', () => {
  beforeEach(() => {
    api.answer = requestFails;
    document.title = 'Page title';
    document.documentElement.removeAttribute('style');
  });

  it('portal header inside the public shell shows the default mark', async () => {
    vi.doMock('@/hooks/use-idea-portal', () => ({
      useIdeaPortal: () => ({
        mode: 'portal',
        paths: { roadmap: '/r', feedback: '/f', changelog: '/c' },
        principal: { name: 'Sam', role: 'staff', brand: null },
        signOut: () => {},
      }),
    }));
    const { PublicBrandedShell } =
      await import('@/app/(public)/public-branded-shell');
    const { PortalShell } =
      await import('@/components/platform/idea-portal/portal-shell');
    render(
      <PublicBrandedShell initialBranding={null}>
        <PortalShell>
          <span />
        </PortalShell>
      </PublicBrandedShell>,
    );
    await requestSettled();

    expect(screen.getAllByRole('img', { name: 'Foundryx' })).not.toHaveLength(
      0,
    );
  });

  it('footer shows no name, and the provider leaves title and colours', async () => {
    const { BrandingProvider } = await import('@/providers/branding-provider');
    const { Footer } =
      await import('@/app/components/layouts/demo1/components/footer');
    const { container } = render(
      <BrandingProvider>
        <Footer />
      </BrandingProvider>,
    );
    await requestSettled();

    expect(container.textContent).toBe('');
    expect(document.title).toBe('Page title');
    expect(document.documentElement.getAttribute('style')).toBeNull();
  });
});
