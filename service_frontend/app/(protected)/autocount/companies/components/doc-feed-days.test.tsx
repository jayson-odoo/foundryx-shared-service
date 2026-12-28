/** Document feeds: days read dd/mm/yyyy like every other date (F1029, N1). */
import type { ReactNode } from 'react';
import { render, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useDocFeedIssuesListConfig } from './use-doc-feed-issues-list-config';
import { useDocFeedRunsListConfig } from './use-doc-feed-runs-list-config';
import { useDocFeedsListConfig } from './use-doc-feeds-list-config';

vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDateTime: (v: string) => v }) }));

const noop = () => {};
const options = {
  feeds: [], onConfigure: noop, onRunNow: noop, onRunSweepNow: noop, onBackfill: noop,
  onStopBackfill: noop, onResumeBackfill: noop, onDiscardBackfill: noop,
};

type Cell = (ctx: unknown) => ReactNode;

function cellText(columns: { id?: string; cell?: unknown }[], id: string, original: object): string | null {
  const cell = columns.find((c) => c.id === id)?.cell as Cell;
  return render(<>{cell({ row: { original } })}</>).container.textContent;
}

describe('document feed days', () => {
  it.each([
    ['2026-12-24', '2026-12-25', '24/12/2026 - 25/12/2026'],
    ['2026-12-24', '2026-12-24', '24/12/2026'],
    [null, null, '-'],
  ])('a run window %s to %s reads %s', (dayFrom, dayTo, expected) => {
    const { result } = renderHook(() => useDocFeedRunsListConfig('co-1'));
    expect(cellText(result.current.columns, 'window', { dayFrom, dayTo })).toBe(expected);
  });

  it.each([['2026-12-25', '25/12/2026'], [null, '-']])('covered through %s reads %s', (cursorDay, expected) => {
    const { result } = renderHook(() => useDocFeedsListConfig(options));
    expect(cellText(result.current.columns, 'cursorDay', { cursorDay })).toBe(expected);
  });

  it.each([['2026-09-29', '29/09/2026'], [null, '-']])('an issue document date %s reads %s', (docDate, expected) => {
    const { result } = renderHook(() => useDocFeedIssuesListConfig('co-1'));
    expect(cellText(result.current.columns, 'docDate', { docDate })).toBe(expected);
  });
});
