import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ScheduledTaskSource } from '@/components/platform/scheduled-tasks';
import type { LeadCleanUp } from '@/types/lead-clean-up';
import { CleanUpCard } from './clean-up-card';

const getCleanUp = vi.fn();
const saveCleanUp = vi.fn();
const getCleanUpHistory = vi.fn();
const listScheduledTasks = vi.fn();
const runScheduledTask = vi.fn();
const getPreference = vi.fn();
const savePreference = vi.fn();
vi.mock('@/services/preferences-service', () => ({
  preferencesService: {
    get: (...a: unknown[]) => getPreference(...a),
    save: (...a: unknown[]) => savePreference(...a),
  },
}));
// Stand-ins for the shared lists (they have their own tests): each calls what the card gives it.
vi.mock('@/components/platform/record-history', () => ({
  RecordHistory: ({ load }: { load: () => Promise<unknown> }) => <button onClick={() => void load()}>load history</button>,
}));
vi.mock('@/components/platform/scheduled-tasks', () => ({
  ScheduledTasksDialog: ({ open, source }: { open: boolean; source: ScheduledTaskSource }) =>
    open ? (
      <>
        <span>{source.managePermission}</span>
        <button onClick={() => void source.list()}>list tasks</button>
        <button onClick={() => void source.run('clean-up')}>run task</button>
      </>
    ) : null,
}));
vi.mock('@/services/lead-capture-service', () => ({
  leadCaptureService: {
    getCleanUp: () => getCleanUp(),
    saveCleanUp: (...a: unknown[]) => saveCleanUp(...a),
    getCleanUpHistory: () => getCleanUpHistory(),
    listScheduledTasks: () => listScheduledTasks(),
    runScheduledTask: (...a: unknown[]) => runScheduledTask(...a),
  },
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), custom: vi.fn(), dismiss: vi.fn() } }));

const OFF: LeadCleanUp = { enabled: false, days: 90, due: 0, undelivered: 0 };
const ON: LeadCleanUp = { enabled: true, days: 90, due: 3, undelivered: 1 };

beforeEach(() => {
  vi.clearAllMocks();
  getPreference.mockResolvedValue(null);
  savePreference.mockResolvedValue(undefined);
  getCleanUpHistory.mockResolvedValue([]);
  listScheduledTasks.mockResolvedValue([]);
  runScheduledTask.mockResolvedValue([]);
  getCleanUp.mockResolvedValue(OFF);
  saveCleanUp.mockResolvedValue(OFF);
});

describe('CleanUpCard', () => {
  it('is off to start with and saves the switch and the days together', async () => {
    render(<CleanUpCard canManage />);
    const toggle = await screen.findByRole('switch');
    expect(toggle).not.toBeChecked();
    const save = screen.getByRole('button', { name: 'Save setting' });
    expect(save).toBeDisabled();
    fireEvent.click(toggle);
    fireEvent.change(screen.getByLabelText('Days after the lead arrived'), { target: { value: '120' } });
    fireEvent.click(save);
    await waitFor(() => expect(saveCleanUp).toHaveBeenCalledWith(true, 120));
  });

  it.each(['', '29', '3651', '9.5', '-90', 'abc'])('refuses "%s" days beside the field', async (value) => {
    render(<CleanUpCard canManage />);
    fireEvent.click(await screen.findByRole('switch'));
    fireEvent.change(screen.getByLabelText('Days after the lead arrived'), { target: { value } });
    fireEvent.click(screen.getByRole('button', { name: 'Save setting' }));
    expect(await screen.findByText('Enter 30 to 3650 days.')).toBeInTheDocument();
    expect(screen.getByLabelText('Days after the lead arrived')).toHaveFocus();
    expect(saveCleanUp).not.toHaveBeenCalled();
  });

  it('says how many undelivered leads are kept and offers no way to delete them', async () => {
    getCleanUp.mockResolvedValue(ON);
    render(<CleanUpCard canManage />);
    expect(await screen.findByText('3 leads will be deleted in the next daily run.')).toBeInTheDocument();
    expect(screen.getByText('1 undelivered lead kept.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /delete/i })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'More' }));
    expect((await screen.findAllByRole('menuitem')).map((i) => i.textContent)).toEqual(['History', 'Scheduled tasks']);
  });

  it('shows someone without the right the setting but no way to change it', async () => {
    getCleanUp.mockResolvedValue(ON);
    render(<CleanUpCard canManage={false} />);
    expect(await screen.findByRole('switch')).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Save setting' })).not.toBeInTheDocument();
  });

  it('opens the history of the setting', async () => {
    render(<CleanUpCard canManage />);
    await userEvent.click(await screen.findByRole('button', { name: 'More' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'History' }));
    await userEvent.click(await screen.findByText('load history'));
    expect(getCleanUpHistory).toHaveBeenCalled();
  });

  it('opens the scheduled tasks; a run loads the setting again, also when someone else changed it', async () => {
    getCleanUp.mockResolvedValue(OFF);
    render(<CleanUpCard canManage />);
    fireEvent.click(await screen.findByRole('switch'));
    getCleanUp.mockResolvedValue(ON);
    fireEvent.click(screen.getByRole('button', { name: 'Save setting' }));
    await screen.findByText(/will be deleted/);
    await userEvent.click(screen.getByRole('button', { name: 'More' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Scheduled tasks' }));
    expect(await screen.findByText('lead_capture.manage')).toBeInTheDocument();
    getCleanUp.mockResolvedValue(OFF);
    fireEvent.click(screen.getByText('run task'));
    await waitFor(() => expect(screen.getByRole('switch', { hidden: true })).not.toBeChecked());
    expect(runScheduledTask).toHaveBeenCalledWith('clean-up');
    expect(screen.getByRole('button', { name: 'Save setting', hidden: true })).toBeDisabled();
  });

  it('offers no run while the page shows days that are not saved', async () => {
    getCleanUp.mockResolvedValue(ON);
    render(<CleanUpCard canManage />);
    fireEvent.change(await screen.findByLabelText('Days after the lead arrived'), { target: { value: '365' } });
    await userEvent.click(screen.getByRole('button', { name: 'More' }));
    expect(await screen.findByRole('menuitem', { name: 'Scheduled tasks' })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('menuitem', { name: 'History' })).not.toHaveAttribute('aria-disabled');
  });

  it('gives its buttons a touch area of 44 px', async () => {
    render(<CleanUpCard canManage />);
    for (const name of ['Save setting', 'More']) {
      expect(await screen.findByRole('button', { name })).toHaveClass('pointer-coarse:after:min-h-11');
    }
  });

  it('says what is new in 12 words or fewer, until this person closes it', async () => {
    const first = render(<CleanUpCard canManage />);
    const hint = await screen.findByText(/^New: /);
    expect(hint.textContent!.split(/\s+/).length).toBeLessThanOrEqual(12);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText(/^New: /)).not.toBeInTheDocument();
    const [key, closed] = savePreference.mock.calls[0];
    first.unmount();
    getPreference.mockImplementation(async (k: string) => (k === key ? closed : null));
    render(<CleanUpCard canManage />);
    await screen.findByRole('switch');
    await waitFor(() => expect(getPreference).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/^New: /)).not.toBeInTheDocument();
  });
});
