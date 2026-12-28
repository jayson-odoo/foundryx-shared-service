import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from '@/lib/toast';
import { Toaster } from '@/components/ui/sonner';
import type { ResourceAction } from '@/components/platform/resource-list/types';
import { ResourceForm } from './resource-form';
import type { ResourceFormConfig } from './types';

/** What a delayed action leaves on the screen. The real toast is used: a mock
 *  would not show what stays. */
const { push, current } = vi.hoisted(() => ({ push: vi.fn(), current: vi.fn() }));

vi.mock('next/navigation', () => ({
  usePathname: () => '/records/rec-1',
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push, prefetch: vi.fn() }),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/terminology-service', () => ({
  terminologyService: { getTerminology: vi.fn().mockResolvedValue({}) },
}));
vi.mock('@/services/pending-actions-service', () => ({
  pendingActionsService: { park: vi.fn(), cancel: vi.fn(), current },
}));

const TRASH: ResourceAction<{ id: string }> = {
  id: 'trash',
  label: 'Trash',
  tone: 'destructive',
  surfaces: { form: true },
  deferred: { actionKey: 'users.trash', entityType: 'user' },
};
const CONFIG: ResourceFormConfig<{ id: string }> = {
  breadcrumb: [{ label: 'Records', href: '/records' }, { label: 'Record' }],
  backHref: '/records',
  title: 'Record One',
  tabs: [{ id: 'details', label: 'Details', render: () => <div>Details tab</div> }],
  actions: [TRASH],
  actionRows: [{ id: 'rec-1' }],
  editable: true,
  isDirty: false,
  onSave: vi.fn(async () => true),
  onCancel: vi.fn(),
};
const OLD_ERROR = 'Turn it off first.';

/** The action is parked when the record opens and ends as `status`. */
async function openAndEnd(status: 'committed' | 'failed') {
  current.mockResolvedValueOnce({
    pending: {
      id: 'pa1',
      actionKey: 'users.trash',
      commitAt: new Date(Date.now() + 5_000).toISOString(),
      windowSeconds: 10,
      status: 'pending',
    },
    lastOutcome: null,
  });
  current.mockResolvedValue({
    pending: null,
    lastOutcome: { id: 'pa1', status, errorText: status === 'failed' ? 'It was refused.' : null },
  });
  render(<ResourceForm config={CONFIG} />);
  await screen.findByText(/Trashing in/);
  act(() => void window.dispatchEvent(new Event('focus')));
}

beforeEach(() => {
  toast.dismiss();
  push.mockClear();
  render(<Toaster />);
});

describe('an error about the open record', () => {
  it('goes away when a delayed action works', async () => {
    act(() => void toast.error(OLD_ERROR, { id: 'record-error' }));
    expect(await screen.findByText(OLD_ERROR)).toBeInTheDocument();
    await openAndEnd('committed');
    expect(await screen.findByText('User trashed.')).toBeInTheDocument();
    expect(push).toHaveBeenCalledWith(expect.stringMatching(/^\/records/));
    await waitFor(() => expect(screen.queryByText(OLD_ERROR)).not.toBeInTheDocument());
  });

  it('is replaced by the error of a delayed action that fails', async () => {
    act(() => void toast.error(OLD_ERROR, { id: 'record-error' }));
    expect(await screen.findByText(OLD_ERROR)).toBeInTheDocument();
    await openAndEnd('failed');
    expect(await screen.findByText('It was refused.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(OLD_ERROR)).not.toBeInTheDocument());
    expect(push).not.toHaveBeenCalled();
  });
});
