import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { SettingsHistoryDialog } from './settings-history-dialog';

const settingsHistory = vi.fn();
vi.mock('@/services/planner3d-service', () => ({
  planner3dService: { settingsHistory: () => settingsHistory() },
}));
vi.mock('@/components/platform/record-history', async () => {
  const { useEffect, useState } = await import('react');
  return {
    // The shared view has its own tests; here only that it gets this record's rows.
    RecordHistory: ({ viewKey, load }: { viewKey: string; load: () => Promise<{ id: string; action: string }[]> }) => {
      const [rows, setRows] = useState<{ id: string; action: string }[]>([]);
      useEffect(() => void load().then(setRows), [load]);
      return <div data-testid={viewKey}>{rows.map((r) => r.action).join()}</div>;
    },
  };
});

it('shows who changed the paid switch in the shared History view, loaded only when open', async () => {
  settingsHistory.mockResolvedValue([
    { id: '1', at: null, who: 'A', onBehalfOf: null, action: 'AI room pictures', from: 'Off', to: 'On' },
  ]);
  const { rerender } = render(<SettingsHistoryDialog open={false} onOpenChange={() => undefined} />);
  expect(settingsHistory).not.toHaveBeenCalled();
  rerender(<SettingsHistoryDialog open onOpenChange={() => undefined} />);
  expect(await screen.findByText('AI room pictures')).toBeTruthy();
  expect(screen.getByTestId('planner3d.settings.history')).toBeTruthy();
});
