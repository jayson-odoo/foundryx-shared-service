import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { LeadCleanUp } from '@/types/lead-capture';
import { CleanUpCard } from './clean-up-card';

const getCleanUp = vi.fn();
const saveCleanUp = vi.fn();
vi.mock('@/services/lead-capture-service', () => ({
  leadCaptureService: {
    getCleanUp: () => getCleanUp(),
    saveCleanUp: (...a: unknown[]) => saveCleanUp(...a),
  },
}));
const start = vi.fn();
vi.mock('@/hooks/use-deferred-action', () => ({
  useDeferredAction: () => ({ state: { status: 'idle' }, dimEntityIds: [], start, cancel: vi.fn(), reset: vi.fn() }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), custom: vi.fn(), dismiss: vi.fn() } }));

const OFF: LeadCleanUp = { enabled: false, days: 90, due: 0, undelivered: 0, countedAt: null };
const ON: LeadCleanUp = { enabled: true, days: 90, due: 3, undelivered: 1, countedAt: '2026-12-22T03:00:00Z' };

beforeEach(() => {
  vi.clearAllMocks();
  getCleanUp.mockResolvedValue(OFF);
  saveCleanUp.mockResolvedValue(OFF);
  start.mockResolvedValue({ commitAt: '2026-12-22T03:00:10Z', windowSeconds: 10, failedCount: 0, parkedEntityIds: [] });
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

  it('warns about undelivered leads and deletes only what the warning covered', async () => {
    getCleanUp.mockResolvedValue(ON);
    render(<CleanUpCard canManage />);
    expect(await screen.findByText('3 leads will be deleted in the next daily run.')).toBeInTheDocument();
    expect(screen.getByText('1 undelivered lead kept')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(start).toHaveBeenCalledWith(
        'lead_capture_clean_up.delete_undelivered',
        { entityType: 'lead_capture_clean_up', entityId: 'undelivered' },
        { countedAt: '2026-12-22T03:00:00Z', days: 90 },
      ),
    );
  });

  it('shows someone without the right the setting but no way to change it', async () => {
    getCleanUp.mockResolvedValue(ON);
    render(<CleanUpCard canManage={false} />);
    expect(await screen.findByRole('switch')).toBeDisabled();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});
