import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { AssignedUsersTab } from './role-form-fields';

vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDateTime: () => '25/12/2026 10:00' }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/services/role-service', () => ({
  roleService: {
    getAssignedUsers: vi.fn(async () => [
      { id: 'u1', name: 'Zzt Person', email: 'zzt.person@example.com', status: 'ACTIVE', assignedAt: '2026-12-25T02:00:00Z' },
    ]),
    listAssignable: vi.fn(async () => []),
  },
}));

it('on a phone a user is two short lines, not a 530px row (F305)', async () => {
  render(<AssignedUsersTab roleId="r1" creating={false} />);
  const remove = await screen.findByRole('button', { name: 'Unassign Zzt Person' });
  const row = remove.parentElement;
  expect(row).toHaveClass('grid-cols-[minmax(0,1fr)_auto]', 'sm:grid-cols-[1fr_140px_120px_40px]');
  expect(remove).toHaveClass('col-start-2', 'row-start-1');
  expect(row).toHaveTextContent('25/12/2026 10:00'); // nothing is dropped on a phone
});
