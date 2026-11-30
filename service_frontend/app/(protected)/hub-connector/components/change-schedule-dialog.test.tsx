import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const getSync = vi.fn();
const setSyncInterval = vi.fn();
vi.mock('@/services/hub-connector-service', () => ({
  hubConnectorService: {
    getSync: (...a: unknown[]) => getSync(...a),
    setSyncInterval: (...a: unknown[]) => setSyncInterval(...a),
  },
}));

import { ChangeScheduleDialog } from './change-schedule-dialog';

beforeEach(() => {
  getSync.mockReset();
  setSyncInterval.mockReset();
});

describe('Change schedule dialog', () => {
  it('loads the saved value, checks the limit on save, saves a valid one', async () => {
    getSync.mockResolvedValue({ intervalMinutes: 10 });
    setSyncInterval.mockResolvedValue({ intervalMinutes: 30 });
    const onSaved = vi.fn();
    render(<ChangeScheduleDialog open onOpenChange={() => {}} onSaved={onSaved} />);
    const input = await screen.findByLabelText('Sync every (minutes) *');
    await waitFor(() => expect((input as HTMLInputElement).value).toBe('10'));
    fireEvent.change(input, { target: { value: '' } });
    expect((input as HTMLInputElement).value).toBe(''); // can be cleared while typing
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
    expect(await screen.findByText('Enter a number of minutes from 1 to 1440.')).toBeTruthy();
    expect(setSyncInterval).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: '30' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
    await waitFor(() => expect(setSyncInterval).toHaveBeenCalledWith(30));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
  });

  it('never hangs: a failed load says so and Try again reloads', async () => {
    getSync.mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce({ intervalMinutes: 15 });
    render(<ChangeScheduleDialog open onOpenChange={() => {}} onSaved={() => {}} />);
    expect(await screen.findByText('Could not load the schedule.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    const input = await screen.findByLabelText('Sync every (minutes) *');
    await waitFor(() => expect((input as HTMLInputElement).value).toBe('15'));
    expect(screen.queryByText('Could not load the schedule.')).toBeNull();
  });
});
