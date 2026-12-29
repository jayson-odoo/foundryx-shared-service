import { fireEvent, screen, waitFor } from '@testing-library/react';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WorkflowRuns } from './workflow-runs';

const { listRuns, getRun } = vi.hoisted(() => ({
  listRuns: vi.fn(),
  getRun: vi.fn(),
}));

const render = (ui: React.ReactElement) =>
  renderWithAdapter(ui, {
    workflows: { listRuns, getRun },
    formatDateTime: (value) => value ?? '',
  });

vi.mock('./run-replay', () => ({
  RunReplay: () => null,
}));

describe('WorkflowRuns status filter', () => {
  beforeEach(() => {
    listRuns.mockResolvedValue({ data: [], total: 0 });
    getRun.mockResolvedValue(null);
  });

  it('searches and selects a status before querying runs', async () => {
    render(<WorkflowRuns workflowId="workflow-1" onDebugInEditor={vi.fn()} />);

    await waitFor(() =>
      expect(listRuns).toHaveBeenCalledWith('workflow-1', {
        page: 0,
        pageSize: 25,
        segment: 'all',
      }),
    );

    fireEvent.click(screen.getByRole('combobox', { name: 'Filter runs by status' }));
    fireEvent.change(screen.getByPlaceholderText('Search…'), {
      target: { value: 'pend' },
    });
    expect(screen.queryByText('Success')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Pending'));

    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith('workflow-1', {
        page: 0,
        pageSize: 25,
        segment: 'pending',
      }),
    );
  });
});

describe('WorkflowRuns - Waiting (plan 31 S6, AC-WFP-65)', () => {
  beforeEach(() => {
    listRuns.mockResolvedValue({ data: [], total: 0 });
    getRun.mockResolvedValue(null);
  });

  it('offers a Waiting segment in the status filter', async () => {
    render(<WorkflowRuns workflowId="workflow-1" onDebugInEditor={vi.fn()} />);
    await waitFor(() => expect(listRuns).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('combobox', { name: 'Filter runs by status' }));
    fireEvent.click(screen.getByText('Waiting'));

    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith('workflow-1', {
        page: 0,
        pageSize: 25,
        segment: 'waiting',
      }),
    );
  });

  it('renders the Waiting badge for a parked run row', async () => {
    listRuns.mockResolvedValue({
      data: [
        {
          id: 'run-1',
          status: 'waiting',
          triggeredBy: 'event',
          isTest: false,
          actorName: 'System',
          startedAt: '2026-08-30T00:00:00Z',
          finishedAt: null,
          durationMs: null,
          versionNumber: 1,
          correlationKey: null,
          error: null,
          createdAt: '2026-08-30T00:00:00Z',
          pausedNodeId: 'ask_1',
        },
      ],
      total: 1,
    });
    render(<WorkflowRuns workflowId="workflow-1" onDebugInEditor={vi.fn()} />);
    expect(await screen.findByText('Waiting')).toBeInTheDocument();
  });
});

describe('WorkflowRuns correlation key', () => {
  it('shows the snapshotted correlation key on a serialized run', async () => {
    listRuns.mockResolvedValue({
      data: [
        {
          id: 'run-1',
          status: 'success',
          triggeredBy: 'event',
          isTest: false,
          actorName: 'System',
          startedAt: '2026-08-30T00:00:00Z',
          finishedAt: '2026-08-30T00:00:01Z',
          durationMs: 1000,
          versionNumber: 1,
          correlationKey: 'conversation-42',
          error: null,
          createdAt: '2026-08-30T00:00:00Z',
        },
      ],
      total: 1,
    });
    render(<WorkflowRuns workflowId="workflow-1" onDebugInEditor={vi.fn()} />);
    expect(await screen.findByText('conversation-42')).toBeInTheDocument();
  });
});

describe('WorkflowRuns initialRunId', () => {
  it('opens the run a host names instead of the newest, once', async () => {
    const run = (id: string) => ({ id, status: 'success', triggeredBy: 'event', isTest: false, actorName: 'System', startedAt: '2026-08-30T00:00:00Z', finishedAt: '2026-08-30T00:00:01Z', durationMs: 1000, versionNumber: 1, correlationKey: null, error: null, createdAt: '2026-08-30T00:00:00Z' });
    listRuns.mockResolvedValue({ data: [run('run-new'), run('run-old')], total: 2 });
    getRun.mockResolvedValue(null);
    render(<WorkflowRuns workflowId="workflow-1" initialRunId="run-old" onDebugInEditor={vi.fn()} />);
    await waitFor(() => expect(getRun).toHaveBeenCalledWith('run-old'));
    expect(getRun).not.toHaveBeenCalledWith('run-new');
  });
});

describe('WorkflowRuns - who a run is about (#1404)', () => {
  it('lists the customer, the channel, who started it and why it stopped', async () => {
    listRuns.mockResolvedValue({
      data: [
        {
          id: 'r1',
          status: 'cancelled',
          startedAt: null,
          durationMs: null,
          contactName: 'Aina Rahman',
          channelName: 'Showroom WhatsApp',
          startedByName: 'Ben',
          stopReason: 'Stopped because Ben replied',
        },
      ],
      total: 1,
    });
    getRun.mockResolvedValue(null);
    render(<WorkflowRuns workflowId="workflow-1" onDebugInEditor={vi.fn()} />);
    expect(await screen.findByText('Aina Rahman · Showroom WhatsApp')).toBeInTheDocument();
    expect(screen.getByText('Started by Ben')).toBeInTheDocument();
    expect(screen.getByText('Stopped because Ben replied')).toBeInTheDocument();
  });
});
