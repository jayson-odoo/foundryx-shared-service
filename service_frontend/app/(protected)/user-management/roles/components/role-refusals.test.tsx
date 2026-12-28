/**
 * Crew browser pass C34 on PR #451: two role flows reached a server refusal
 * (403 permission ceiling, 409 last active Admin) but showed nothing on
 * screen. A refused Submit must answer on screen (standing rule D19).
 */
import { act, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '@/lib/api-client';
import type { RoleDetail, RoleUser } from '@/types/role';

const h = vi.hoisted(() => ({
  toastError: vi.fn(),
  get: vi.fn(),
  update: vi.fn(),
  removeUser: vi.fn(),
  getAssignedUsers: vi.fn(),
  listAssignable: vi.fn(),
}));

vi.mock('@/lib/toast', () => ({
  toast: { success: vi.fn(), error: (...a: unknown[]) => h.toastError(...a), fxDone: vi.fn() },
}));
vi.mock('@/services/role-service', () => ({
  roleService: {
    get: (...a: unknown[]) => h.get(...a),
    update: (...a: unknown[]) => h.update(...a),
    create: vi.fn(),
    getAt: vi.fn(),
    removeUser: (...a: unknown[]) => h.removeUser(...a),
    assignUsers: vi.fn(),
    getAssignedUsers: (...a: unknown[]) => h.getAssignedUsers(...a),
    listAssignable: (...a: unknown[]) => h.listAssignable(...a),
  },
}));
vi.mock('@/services/permission-service', () => ({
  permissionService: { catalog: () => Promise.resolve([]) },
}));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/user-management/roles/role-admin',
}));
vi.mock('next/link', () => ({
  default: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('next-auth/react', () => ({ useSession: () => ({ data: { user: { permissions: ['roles.update'] } }, status: 'authenticated' }) }));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/preferences-service', () => ({
  preferencesService: { get: vi.fn(async () => null), save: vi.fn(async () => undefined) },
}));
vi.mock('@/services/terminology-service', () => ({ terminologyService: { getTerminology: vi.fn(async () => ({})) } }));
vi.mock('@/providers/import-activity-provider', () => ({ useImportActivity: () => ({ openImport: vi.fn() }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({ formatDmyDateTime: () => '22/12/2026, 9:00 am' }),
}));
const { NO_ACTIONS } = vi.hoisted(() => ({ NO_ACTIONS: [] as never[] }));
vi.mock('./use-role-actions', () => ({ useRoleActions: () => NO_ACTIONS }));

import { AssignedUsersTab } from './role-form-fields';
import { useRoleForm } from './use-role-form';

const ROLE: RoleDetail = {
  id: 'role-finance',
  name: 'Finance',
  description: null,
  isSystem: false,
  userCount: 1,
  permissionCount: 1,
  createdAt: '2026-12-22T01:00:00Z',
  permissionKeys: ['users.create'],
};

const ADMIN: RoleUser = {
  id: 'user-admin',
  name: 'Admin User',
  email: 'admin@example.com',
  avatar: null,
  status: 'ACTIVE',
  assignedAt: '2026-12-22T01:00:00Z',
};

beforeEach(() => {
  vi.clearAllMocks();
  h.getAssignedUsers.mockResolvedValue([ADMIN]);
  h.listAssignable.mockResolvedValue([]);
});

describe('role form Save refused', () => {
  it('toasts the server message and keeps the form open', async () => {
    const message = 'You can only change users whose permissions you also have.';
    h.get.mockResolvedValue(ROLE);
    h.update.mockRejectedValueOnce(new ApiError(message, 403));
    const { result } = renderHook(() => useRoleForm('role-finance', false));
    await waitFor(() => expect(result.current.config).not.toBeNull());

    let ok: boolean | undefined;
    await act(async () => {
      ok = await result.current.config!.onSave();
    });

    expect(ok).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(message);
  });
});

describe('Assigned users: removing the only Admin refused', () => {
  it('toasts the server message and the user stays listed', async () => {
    const message = 'A tenant needs at least one active Admin.';
    h.removeUser.mockRejectedValueOnce(new ApiError(message, 409));
    render(<AssignedUsersTab roleId="role-admin" creating={false} roleName="Admin" />);
    const user = userEvent.setup();
    const row = (await screen.findByText('Admin User')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Actions' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Unassign' }));

    await waitFor(() => expect(h.toastError).toHaveBeenCalledWith(message));
    expect(screen.getByText('Admin User')).toBeInTheDocument();
  });
});
