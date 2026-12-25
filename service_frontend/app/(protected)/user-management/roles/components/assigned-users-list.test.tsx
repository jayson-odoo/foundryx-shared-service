import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { AssignedUsersTab } from './role-form-fields';

const h = vi.hoisted(() => ({ push: vi.fn(), removeUser: vi.fn(), users: vi.fn() }));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: h.push, replace: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/user-management/roles/r1',
}));
vi.mock('next-auth/react', () => ({ useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }) }));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/preferences-service', () => ({
  preferencesService: { get: vi.fn(async () => null), save: vi.fn(async () => undefined) },
}));
vi.mock('@/services/terminology-service', () => ({ terminologyService: { getTerminology: vi.fn(async () => ({})) } }));
vi.mock('@/providers/import-activity-provider', () => ({ useImportActivity: () => ({ openImport: vi.fn() }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/services/role-service', () => ({
  roleService: {
    getAssignedUsers: h.users,
    listAssignable: vi.fn(async () => []),
    removeUser: h.removeUser,
  },
}));

const USER = { id: 'u1', name: 'Zzt Person', email: 'zzt.person@example.com', avatar: null, status: 'ACTIVE', assignedAt: '2026-12-25T02:00:00Z' };

beforeEach(() => {
  vi.clearAllMocks();
  h.users.mockImplementation(async () => [USER]);
  h.removeUser.mockResolvedValue(undefined);
});

const row = async () => (await screen.findByText('Zzt Person')).closest('tr')!;

it('a user is one row with one value per column, also on a phone (F305)', async () => {
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  const cells = within(await row()).getAllByRole('cell');
  const holding = (text: string) => cells.filter((c) => c.textContent?.includes(text));
  expect(holding('Zzt Person')).toHaveLength(1);
  expect(holding('zzt.person@example.com')).toHaveLength(1);
  expect(holding('Zzt Person')[0]).not.toBe(holding('zzt.person@example.com')[0]);
  expect(holding('Active')).toHaveLength(1);
  for (const title of ['Name', 'Email', 'Joined', 'Status']) {
    expect(screen.getByRole('columnheader', { name: new RegExp(title) })).toBeInTheDocument();
  }
});

it('Unassign sits in the row menu and the list reads again', async () => {
  const user = userEvent.setup();
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await user.click(within(await row()).getByRole('button', { name: 'Actions' }));
  h.users.mockImplementation(async () => []);
  await user.click(await screen.findByRole('menuitem', { name: 'Unassign' }));
  expect(h.removeUser).toHaveBeenCalledWith('r1', 'u1');
  await waitFor(() => expect(screen.queryByText('Zzt Person')).not.toBeInTheDocument());
});

it("a row opens the user's page without this list's state in the address", async () => {
  const user = userEvent.setup();
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  expect(within(await row()).getByRole('link', { name: /Zzt Person/ })).toHaveAttribute('href', '/user-management/users/u1');
  await user.click(screen.getByText('zzt.person@example.com'));
  expect(h.push).toHaveBeenCalledWith('/user-management/users/u1');
});
