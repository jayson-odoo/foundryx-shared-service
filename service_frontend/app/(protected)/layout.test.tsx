import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ProtectedLayout from './layout';

/** F665: a signed-out visit never shows an empty page, and a page change that gets no answer does not end there. */
const { push, session } = vi.hoisted(() => ({ push: vi.fn(), session: { current: {} as object } }));
vi.mock('next/navigation', () => ({ useRouter: () => router }));
const router = vi.hoisted(() => ({ push: (path: string) => push(path) }));
vi.mock('next-auth/react', () => ({ useSession: () => session.current }));
vi.mock('@/hooks/use-session-sync', () => ({ useSessionSync: vi.fn() }));
vi.mock('@/components/common/screen-loader', () => ({ ScreenLoader: () => <div role="status">wait</div> }));
const { Through } = vi.hoisted(() => {
  function Through({ children }: { children?: React.ReactNode }) {
    return <>{children}</>;
  }
  return { Through };
});
vi.mock('@/components/platform/document-drive', () => ({
  DownloadsProvider: Through,
  UploadManagerProvider: Through,
  MyDownloadsDrawer: () => null,
  UploadActivityDrawer: () => null,
}));
vi.mock('@/components/impersonation/impersonation-banner', () => ({ ImpersonationBanner: () => null }));
vi.mock('@/components/platform/workflow-canvas/dashboard-adapter', () => ({ DashboardBuilderAdapter: Through }));
vi.mock('@/providers/import-activity-provider', () => ({ ImportActivityProvider: Through }));
vi.mock('@/providers/jobs-activity-provider', () => ({ JobsActivityProvider: Through }));
vi.mock('../components/layouts/demo1/demo1-layout', () => ({ Demo1Layout: Through }));

const assign = vi.fn();
const page = () => <ProtectedLayout>the page</ProtectedLayout>;

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  vi.stubGlobal('location', { ...window.location, assign });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('ProtectedLayout', () => {
  it('signed out: keeps the loader on the screen while sign-in opens', () => {
    session.current = { data: null, status: 'unauthenticated' };
    render(page());
    expect(push).toHaveBeenCalledWith('/signin');
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('signed out: loads sign-in as a new page when the page change gets no answer', () => {
    session.current = { data: null, status: 'unauthenticated' };
    render(page());
    act(() => void vi.advanceTimersByTime(4_900));
    expect(assign).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(200));
    expect(assign.mock.calls).toEqual([['/signin']]);
  });

  it('does not load it again once sign-in has opened', () => {
    session.current = { data: null, status: 'unauthenticated' };
    const { unmount } = render(page());
    unmount();
    act(() => void vi.advanceTimersByTime(10_000));
    expect(assign).not.toHaveBeenCalled();
  });

  it('signed in: shows the page and goes nowhere', () => {
    session.current = { data: { user: {} }, status: 'authenticated' };
    render(page());
    act(() => void vi.advanceTimersByTime(10_000));
    expect(screen.getByText('the page')).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });
});
