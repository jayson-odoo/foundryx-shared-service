import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import Planner3dSettingsPage from './page';

vi.mock('@/components/common/require-permission', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/platform/page-header', () => ({
  PageHeader: ({ actions }: { actions: React.ReactNode }) => <>{actions}</>,
}));
vi.mock('@/components/platform/scheduled-tasks', () => ({ ScheduledTasksDialog: () => null }));
vi.mock('./components/planner3d-settings-form', () => ({ Planner3dSettingsForm: () => null }));
vi.mock('./components/settings-history-dialog', () => ({
  SettingsHistoryDialog: ({ open }: { open: boolean }) => (open ? <p>history open</p> : null),
}));

it('opens the history from the gear menu', async () => {
  render(<Planner3dSettingsPage />);
  expect(screen.queryByText('history open')).toBeNull();
  fireEvent.keyDown(screen.getByRole('button', { name: 'Settings' }), { key: 'Enter' });
  fireEvent.click(await screen.findByRole('menuitem', { name: 'History' }));
  expect(await screen.findByText('history open')).toBeTruthy();
});
