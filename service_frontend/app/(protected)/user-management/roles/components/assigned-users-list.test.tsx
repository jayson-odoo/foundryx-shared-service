import {
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { AssignedUsersTab } from './role-form-fields';
import { useAssignedUsersList } from './use-assigned-users-list';

const h = vi.hoisted(() => ({
  push: vi.fn(),
  removeUser: vi.fn(),
  assignUsers: vi.fn(),
  users: vi.fn(),
  assignable: vi.fn(),
  permissions: ['roles.update'],
}));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: h.push, replace: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/user-management/roles/r1',
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { permissions: h.permissions } },
    status: 'authenticated',
  }),
}));
vi.mock('@/lib/impersonation-store', () => ({
  useImpersonationSession: () => null,
}));
vi.mock('@/services/preferences-service', () => ({
  preferencesService: {
    get: vi.fn(async () => null),
    save: vi.fn(async () => undefined),
  },
}));
vi.mock('@/services/terminology-service', () => ({
  terminologyService: { getTerminology: vi.fn(async () => ({})) },
}));
vi.mock('@/providers/import-activity-provider', () => ({
  useImportActivity: () => ({ openImport: vi.fn() }),
}));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/services/role-service', () => ({
  roleService: {
    getAssignedUsers: h.users,
    listAssignable: h.assignable,
    assignUsers: h.assignUsers,
    removeUser: h.removeUser,
  },
}));

const USER = {
  id: 'u1',
  name: 'Zzt Person',
  email: 'zzt.person@example.com',
  avatar: null,
  status: 'ACTIVE',
  assignedAt: '2026-12-25T02:00:00Z',
};

beforeEach(() => {
  vi.clearAllMocks();
  h.permissions = ['roles.update'];
  h.assignable.mockResolvedValue([
    {
      id: 'u9',
      name: 'Zzt New',
      email: 'zzt.new@example.com',
      avatar: null,
      status: 'ACTIVE',
    },
  ]);
  h.users.mockImplementation(async () => [USER]);
  h.removeUser.mockResolvedValue(undefined);
});

const row = async () => (await screen.findByText('Zzt Person')).closest('tr')!;

it('a user is one row with one value per column, also on a phone (F305)', async () => {
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  const cells = within(await row()).getAllByRole('cell');
  const holding = (text: string) =>
    cells.filter((c) => c.textContent?.includes(text));
  expect(holding('Zzt Person')).toHaveLength(1);
  expect(holding('zzt.person@example.com')).toHaveLength(1);
  expect(holding('Zzt Person')[0]).not.toBe(
    holding('zzt.person@example.com')[0],
  );
  expect(holding('Active')).toHaveLength(1);
  expect(cells.some((c) => /^25\/12\/2026, /.test(c.textContent ?? ''))).toBe(
    true,
  );
  for (const title of ['Name', 'Email', 'Joined', 'Status']) {
    expect(
      screen.getByRole('columnheader', { name: new RegExp(title) }),
    ).toBeInTheDocument();
  }
});

it('Unassign sits in the row menu and the list reads again', async () => {
  const user = userEvent.setup();
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await user.click(
    within(await row()).getByRole('button', { name: 'Actions' }),
  );
  h.users.mockImplementation(async () => []);
  await user.click(await screen.findByRole('menuitem', { name: 'Unassign' }));
  expect(h.removeUser).toHaveBeenCalledWith('r1', 'u1');
  await waitFor(() =>
    expect(screen.queryByText('Zzt Person')).not.toBeInTheDocument(),
  );
});

it("a row opens the user's page without this list's state in the address", async () => {
  const user = userEvent.setup();
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  expect(
    within(await row()).getByRole('link', { name: /Zzt Person/ }),
  ).toHaveAttribute('href', '/user-management/users/u1');
  await user.click(screen.getByText('zzt.person@example.com'));
  expect(h.push).toHaveBeenCalledWith('/user-management/users/u1');
});

it('sorts by Joined and Status, newest first to begin with', async () => {
  const user = userEvent.setup();
  h.users.mockImplementation(async () => [
    {
      ...USER,
      id: 'a',
      name: 'Zzt Old',
      status: 'INVITED',
      assignedAt: '2026-12-01T00:00:00Z',
    },
    {
      ...USER,
      id: 'b',
      name: 'Zzt New',
      status: 'BLOCKED',
      assignedAt: '2026-12-20T00:00:00Z',
    },
    {
      ...USER,
      id: 'c',
      name: 'Zzt Mid',
      status: 'ACTIVE',
      assignedAt: '2026-12-10T00:00:00Z',
    },
  ]);
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  const names = () =>
    screen.getAllByText(/^Zzt (Old|New|Mid)$/).map((e) => e.textContent);
  await screen.findByText('Zzt Old');
  expect(names()).toEqual(['Zzt New', 'Zzt Mid', 'Zzt Old']);
  await user.click(screen.getByRole('button', { name: 'Status' }));
  await waitFor(() =>
    expect(names()).toEqual(['Zzt Mid', 'Zzt New', 'Zzt Old']),
  );
});

it('the search reaches the server', async () => {
  const user = userEvent.setup();
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await row();
  await user.type(screen.getByPlaceholderText('Search assigned users…'), 'zzt');
  await waitFor(() => expect(h.users).toHaveBeenLastCalledWith('r1', 'zzt'));
});

it('without roles.update there is nothing to press that the server refuses', async () => {
  h.permissions = ['roles.read'];
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  expect(
    within(await row()).queryByRole('button', { name: 'Actions' }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Assign user' }),
  ).not.toBeInTheDocument();
});

it('a refused assignment says why and keeps the picks', async () => {
  const user = userEvent.setup();
  h.assignUsers.mockRejectedValue(new Error('You cannot grant this role.'));
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await row();
  await user.click(screen.getByRole('button', { name: 'Assign user' }));
  await user.click(
    within(await screen.findByRole('dialog')).getByRole('combobox'),
  );
  await user.click(await screen.findByRole('option', { name: /Zzt New/ }));
  await user.keyboard('{Escape}');
  await user.click(await screen.findByRole('button', { name: 'Assign' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'You cannot grant this role.',
  );
  expect(screen.getByRole('button', { name: 'Assign' })).toBeEnabled();
});

it('a save under way keeps the popup open, so a refusal is always seen', async () => {
  const user = userEvent.setup();
  let refuse!: (e: Error) => void;
  h.assignUsers.mockImplementation(
    () => new Promise((_, reject) => (refuse = reject)),
  );
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await row();
  await user.click(screen.getByRole('button', { name: 'Assign user' }));
  await user.click(
    within(await screen.findByRole('dialog')).getByRole('combobox'),
  );
  await user.click(await screen.findByRole('option', { name: /Zzt New/ }));
  await user.keyboard('{Escape}');
  await user.click(await screen.findByRole('button', { name: 'Assign' }));
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  await user.keyboard('{Escape}');
  refuse(new Error('You cannot grant this role.'));
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'You cannot grant this role.',
  );
});

it('users that could not be loaded are an error with Try again, not an empty list', async () => {
  const user = userEvent.setup();
  h.assignable.mockRejectedValueOnce(new Error('Server is busy.'));
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await row();
  await user.click(screen.getByRole('button', { name: 'Assign user' }));
  const dialog = await screen.findByRole('dialog');
  expect(await within(dialog).findByRole('alert')).toHaveTextContent(
    'Server is busy.',
  );
  await user.click(within(dialog).getByRole('button', { name: 'Try again' }));
  await user.click(await within(dialog).findByRole('combobox'));
  expect(
    await screen.findByRole('option', { name: /Zzt New/ }),
  ).toBeInTheDocument();
});

it('filters by status', async () => {
  const { result } = renderHook(() =>
    useAssignedUsersList({
      roleId: 'r1',
      version: 0,
      onAssign: vi.fn(),
      onUnassign: vi.fn(),
    }),
  );
  h.users.mockImplementation(async () => [
    USER,
    { ...USER, id: 'u2', status: 'BLOCKED' },
  ]);
  const status = result.current.filterFields.find((f) => f.field === 'status');
  expect(status?.options?.map((o) => o.value)).toContain('BLOCKED');
  const list = await result.current.fetcher({
    page: 0,
    pageSize: 25,
    search: '',
    sort: null,
    statusView: 'active',
    filter: {
      kind: 'group',
      combinator: 'and',
      rules: [
        {
          kind: 'condition',
          field: 'status',
          operator: 'in',
          value: ['BLOCKED'],
        },
      ],
    },
  });
  expect(list.data.map((u) => u.id)).toEqual(['u2']);
});

it('says once where assigning moved, only to people who can assign', async () => {
  const { unmount } = render(<AssignedUsersTab roleId="r1" creating={false} />);
  expect(
    await screen.findByText('New: Assign user is on the list.'),
  ).toBeInTheDocument();
  unmount();
  h.permissions = [];
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  await row();
  expect(
    screen.queryByText('New: Assign user is on the list.'),
  ).not.toBeInTheDocument();
});
