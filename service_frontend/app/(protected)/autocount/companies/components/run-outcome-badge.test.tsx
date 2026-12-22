import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { AutocountSyncRun } from '@/types/autocount';
import { RunOutcomeBadge } from './use-runs-list-config';

// SS-KNOCKOFFS-NULL-KEY 2b - the Runs list never shows plain "Success" for a
// push with failed sends.

function run(over: Partial<AutocountSyncRun>): AutocountSyncRun {
  return {
    id: 'r1',
    entityType: 'ar_outstanding',
    jobId: 'j1',
    windowFrom: null,
    windowTo: null,
    fetchedCount: 0,
    stagedCount: 0,
    failedCount: 0,
    pushedCount: 0,
    outcome: 'SUCCESS',
    error: null,
    truncated: false,
    watermarkAdvancedTo: null,
    startedAt: null,
    finishedAt: null,
    mode: 'manual',
    rowsScanned: 0,
    addedCount: 0,
    updatedCount: 0,
    deletedCount: 0,
    durationMs: null,
    skipReason: null,
    ...over,
  };
}

describe('RunOutcomeBadge', () => {
  it('shows Delivered with errors for a partly failed push', () => {
    render(<RunOutcomeBadge run={run({ requests: 3, requestsFailed: 1 })} />);
    expect(
      screen.getByText('Delivered with errors (1 of 3 sends failed)'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Success')).not.toBeInTheDocument();
  });

  it('shows Not delivered when every send failed', () => {
    render(<RunOutcomeBadge run={run({ requests: 2, requestsFailed: 2 })} />);
    expect(screen.getByText('Not delivered')).toBeInTheDocument();
  });

  it('keeps Success for a clean push and Failed for a failed run', () => {
    const { unmount } = render(
      <RunOutcomeBadge run={run({ requests: 3, requestsFailed: 0 })} />,
    );
    expect(screen.getByText('Success')).toBeInTheDocument();
    unmount();
    render(
      <RunOutcomeBadge
        run={run({ outcome: 'FAILED', requests: 2, requestsFailed: 2 })}
      />,
    );
    expect(screen.getByText('Failed')).toBeInTheDocument();
  });
});
