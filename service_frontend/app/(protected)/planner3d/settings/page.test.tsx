import { fireEvent, render, screen } from '@testing-library/react';
import { useRouter, useSearchParams } from 'next/navigation';
import { expect, it, vi } from 'vitest';
import Planner3dSettingsPage from './page';

vi.mock('next/navigation', () => ({
  useRouter: vi.fn(),
  useSearchParams: vi.fn(),
  usePathname: () => '/planner3d/settings',
}));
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
  SettingsHistoryDialog: ({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) =>
    open ? <button onClick={() => onOpenChange(false)}>history open</button> : null,
}));

const replace = vi.fn();
const at = (search: string) => {
  vi.mocked(useRouter).mockReturnValue({ replace } as unknown as ReturnType<typeof useRouter>);
  vi.mocked(useSearchParams).mockReturnValue(
    new URLSearchParams(search) as unknown as ReturnType<typeof useSearchParams>,
  );
};

it('opens the history from the gear menu, in the address', async () => {
  at('');
  render(<Planner3dSettingsPage />);
  expect(screen.queryByText('history open')).toBeNull();
  fireEvent.keyDown(screen.getByRole('button', { name: 'Settings' }), { key: 'Enter' });
  fireEvent.click(await screen.findByRole('menuitem', { name: 'History' }));
  expect(replace.mock.lastCall?.[0]).toMatch(/\?view=history$/);
});

it('Back from a linked connection finds the history open again; closing it clears the address', () => {
  at('view=history&ctx=abc');
  render(<Planner3dSettingsPage />);
  fireEvent.click(screen.getByText('history open'));
  expect(replace.mock.lastCall?.[0]).not.toContain('?');
});
