import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import type { HistorySource } from '@/components/platform/record-history';
import type { HistoryEntry } from '@/types/record-history';
import { SettingsHistoryDialog } from './settings-history-dialog';

const { settingsHistory, exportSettingsHistory, can } = vi.hoisted(() => ({
  settingsHistory: vi.fn(),
  exportSettingsHistory: vi.fn(),
  can: vi.fn(),
}));
vi.mock('@/services/planner3d-service', () => ({ planner3dService: { settingsHistory, exportSettingsHistory } }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ timeZone: 'UTC' }) }));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can, ready: true, permissions: new Set() }) }));
vi.mock('@/components/platform/record-history', async () => {
  const { useEffect, useState } = await import('react');
  return {
    // The shared view has its own tests; here only what this record gives it.
    RecordHistory: ({ viewKey, source }: { viewKey: string; source: HistorySource }) => {
      const [rows, setRows] = useState<HistoryEntry[]>([]);
      useEffect(() => void source.fetchPage({ page: 0, pageSize: 25 }).then((r) => setRows(r.data)), [source]);
      return (
        <div data-testid={viewKey}>
          {rows.map((r) => `${r.action} ${r.to} ${r.fromHref ?? 'no link'} ${r.toHref ?? 'no link'}`).join()}
        </div>
      );
    },
  };
});

const row = {
  id: '1', at: null, who: 'A', onBehalfOf: null, action: 'Gemini connection', from: 'Old', to: 'Gemini A',
  fromConnectionId: null, toConnectionId: 'c-1',
};
beforeEach(() => {
  vi.clearAllMocks();
  settingsHistory.mockResolvedValue({ data: [row], total: 1 });
  can.mockReturnValue(true);
});

it('shows who changed the paid switch in the shared History view, loaded only when open', async () => {
  const { rerender } = render(<SettingsHistoryDialog open={false} onOpenChange={() => undefined} />);
  expect(settingsHistory).not.toHaveBeenCalled();
  rerender(<SettingsHistoryDialog open onOpenChange={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId('planner3d.settings.history').textContent).toBe(
      'Gemini connection Gemini A no link /settings/integrations/c-1',
    ),
  );
});

it('a person who may not open connections gets the name without a link', async () => {
  can.mockImplementation((key: string) => key !== 'integrations.read');
  render(<SettingsHistoryDialog open onOpenChange={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId('planner3d.settings.history').textContent).toBe('Gemini connection Gemini A no link no link'),
  );
});
