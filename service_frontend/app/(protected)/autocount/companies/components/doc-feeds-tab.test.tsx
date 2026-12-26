/**
 * sprint-5/14 S0 - red test for the "Document feeds" tab (AC-14-90..92).
 *
 * `doc-feeds-tab.tsx` does not exist yet (S1 builds it against the mock
 * overlay) - the `await import('./doc-feeds-tab')` below fails at runtime
 * (module not found), which IS the expected red (D21 house convention:
 * import errors are acceptable red for a not-yet-built component).
 */
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, describe, expect, expectTypeOf, it, vi } from 'vitest';
import type { DocFeedKey, DocFeedRunKind } from '@/types/autocount';

// The Resource shell itself reads `next-auth/react`'s `useSession` directly
// (column-preference persistence) - unmocked, jsdom's fetch stub throws on
// the relative `/api/auth/session` URL (noisy but harmless); every other
// `ResourceList`-rendering test in this codebase stubs it the same way.
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));

vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({
    formatDate: (v: string) => v,
    formatDateTime: (v: string) => v,
    formatTime: (v: string) => v,
  }),
}));

vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({ can: () => true, ready: true, permissions: new Set<string>(['autocount.sync.run']) }),
}));

const getDocFeeds = vi.fn();
const runDocFeed = vi.fn();
// sprint-5/14 S1 coder note: the tab ALSO mounts the runs + issues embedded
// lists straight away (D17's "stacks three embedded ResourceLists") - these
// two stub empty pages so the whole tab renders; only `getDocFeeds`/
// `runDocFeed` above are asserted on.
const listDocFeedRuns = vi.fn().mockResolvedValue({ data: [], total: 0, page: 0 });
const listDocFeedIssues = vi.fn().mockResolvedValue({ data: [], total: 0, page: 0 });
vi.mock('@/services/autocount-service', () => ({
  autocountService: {
    getDocFeeds: (...a: unknown[]) => getDocFeeds(...a),
    runDocFeed: (...a: unknown[]) => runDocFeed(...a),
    listDocFeedRuns: (...a: unknown[]) => listDocFeedRuns(...a),
    listDocFeedIssues: (...a: unknown[]) => listDocFeedIssues(...a),
  },
}));

function feedItem(over: Record<string, unknown> = {}) {
  return {
    feed: 'delivery_orders',
    book: 'db1',
    mode: 'off',
    connectionId: null,
    cursorDay: null,
    fullBackfillDoneAt: null,
    contractGate: null,
    retryableCount: 0,
    failedCount: 0,
    lastRun: null,
    backfill: null,
    ...over,
  };
}

describe('DocFeedsTab (AC-14-90)', () => {
  // The first `await import('./doc-feeds-tab')` cold-loads the whole
  // Resource shell (~4-5s locally, far more on a loaded CI runner) - inside
  // a test body it ate the 5s test budget and starved the first findByText
  // (CI flake 2026-10-14). Warm it once here, under its own hook timeout;
  // every test's dynamic import below then resolves from the module cache.
  beforeAll(async () => {
    await import('./doc-feeds-tab');
  }, 60_000);

  it('lists the two feeds with book, mode, waiting and failed counts', async () => {
    getDocFeeds.mockResolvedValue({
      feeds: [
        feedItem({ feed: 'delivery_orders', mode: 'push', retryableCount: 2, failedCount: 1 }),
        feedItem({ feed: 'goods_receive_notes' }),
      ],
      eligibleConnections: [],
    });
    const { DocFeedsTab } = await import('./doc-feeds-tab');

    render(<DocFeedsTab companyId="co-1" />);

    expect(await screen.findByText(/delivery orders/i, {}, { timeout: 5000 })).toBeInTheDocument();
    expect(await screen.findByText(/goods receive notes/i)).toBeInTheDocument();
    expect(screen.queryByText(/branches/i)).not.toBeInTheDocument();
  });

  it('AC-14-46/47 - the tab fed by the service mock shows the three feed rows, never a Branches row', async () => {
    // The mock IS the Phase 1 backend spec (`getDocFeeds` answers what
    // `GET /autocount/doc-feeds/{company}` must), so wiring it into the tab
    // pins the whole seam: two feeds in, two rows out.
    const { mockAutocountService } = await import('@/services/autocount-service.mock');
    const view = await mockAutocountService.getDocFeeds('co-tab-mock');
    getDocFeeds.mockResolvedValue(view);
    const { DocFeedsTab } = await import('./doc-feeds-tab');

    render(<DocFeedsTab companyId="co-tab-mock" />);

    expect(await screen.findByText(/delivery orders/i, {}, { timeout: 5000 })).toBeInTheDocument();
    expect(await screen.findByText(/goods receive notes/i)).toBeInTheDocument();
    expect(await screen.findByText(/project registrations/i)).toBeInTheDocument();
    expect(view.feeds).toHaveLength(3);
    expect(screen.queryByText(/branches/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^branch$/i)).not.toBeInTheDocument();
  });

  it('AC-14-46 - the DocFeedKey type accepts only the three document feeds (plan 72)', () => {
    // Compile-time pin (tsc / `next build`); the runtime pin is AC_DOC_FEED_KEYS
    // in autocount-meta.test.ts and the mock-service test above.
    expectTypeOf<DocFeedKey>().toEqualTypeOf<
      'delivery_orders' | 'goods_receive_notes' | 'project_registrations'
    >();
    expectTypeOf<DocFeedRunKind>().toEqualTypeOf<'poll' | 'sweep' | 'backfill'>();
    const keys = [
      'delivery_orders',
      'goods_receive_notes',
      'project_registrations',
    ] as const satisfies readonly DocFeedKey[];
    expect(keys).toHaveLength(3);
  });

  it('offers a Run now action gated by autocount.sync.run', async () => {
    getDocFeeds.mockResolvedValue({
      feeds: [feedItem({ feed: 'delivery_orders', mode: 'push' })],
      eligibleConnections: [],
    });
    const { DocFeedsTab } = await import('./doc-feeds-tab');

    render(<DocFeedsTab companyId="co-1" />);

    // Row actions render through the shell's `ActionMenu` (AC-14-92) - a "…"
    // trigger opening a menu, same as every other Resource-shell list (e.g.
    // `use-entities-list-config.tsx`'s row menu); its items render once
    // opened.
    // Longer timeout than the default 1000ms - under the FULL suite's
    // parallel load (429+ files) three embedded `ResourceList`s settling can
    // outrun the default (a real flake seen only in-suite, never isolated).
    const trigger = await screen.findByRole('button', { name: /actions/i }, { timeout: 5000 });
    await userEvent.click(trigger);
    expect(await screen.findByRole('menuitem', { name: /run now/i })).toBeInTheDocument();
  });

  it('S6 (review round 1) - hides Backfill while a stopped backfill is still open', async () => {
    getDocFeeds.mockResolvedValue({
      feeds: [
        feedItem({
          feed: 'delivery_orders', mode: 'push',
          backfill: {
            id: 'bf-1', status: 'stopped', dryRun: false,
            fromDay: '2023-01-01', toDay: '2026-09-29', nextDay: '2026-01-01',
            daysTotal: 100, daysDone: 10, error: 'boom',
          },
        }),
      ],
      eligibleConnections: [],
    });
    const { DocFeedsTab } = await import('./doc-feeds-tab');

    render(<DocFeedsTab companyId="co-1" />);

    const trigger = await screen.findByRole('button', { name: /actions/i }, { timeout: 5000 });
    await userEvent.click(trigger);
    // "Backfill" (start a NEW one) would always 409 (BACKFILL_OPEN) while a
    // `stopped` backfill still exists - only valid options are ever listed
    // (foolproof-UI). Resume/Discard cover a stopped backfill instead.
    expect(screen.queryByRole('menuitem', { name: /^backfill$/i })).not.toBeInTheDocument();
    expect(await screen.findByRole('menuitem', { name: /resume backfill/i })).toBeInTheDocument();
    expect(await screen.findByRole('menuitem', { name: /discard backfill/i })).toBeInTheDocument();
    // RS1 (review round 2) - Stop on an already-stopped backfill is a no-op.
    expect(screen.queryByRole('menuitem', { name: /stop backfill/i })).not.toBeInTheDocument();
  });

  it('RS1 (review round 2) - offers Stop backfill only while the backfill is running', async () => {
    getDocFeeds.mockResolvedValue({
      feeds: [
        feedItem({
          feed: 'delivery_orders', mode: 'push',
          backfill: {
            id: 'bf-1', status: 'running', dryRun: false,
            fromDay: '2023-01-01', toDay: '2026-09-29', nextDay: '2026-01-01',
            daysTotal: 100, daysDone: 10, error: null,
          },
        }),
      ],
      eligibleConnections: [],
    });
    const { DocFeedsTab } = await import('./doc-feeds-tab');

    render(<DocFeedsTab companyId="co-1" />);

    const trigger = await screen.findByRole('button', { name: /actions/i }, { timeout: 5000 });
    await userEvent.click(trigger);
    expect(await screen.findByRole('menuitem', { name: /stop backfill/i })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /resume backfill/i })).not.toBeInTheDocument();
  });

  it('S-1 (round 2) - an Off feed offers neither Backfill nor Resume backfill', async () => {
    getDocFeeds.mockResolvedValue({
      feeds: [feedItem({ feed: 'delivery_orders', mode: 'off' })],
      eligibleConnections: [],
    });
    const { DocFeedsTab } = await import('./doc-feeds-tab');
    render(<DocFeedsTab companyId="co-1" />);
    const trigger = await screen.findByRole('button', { name: /actions/i }, { timeout: 5000 });
    await userEvent.click(trigger);
    expect(await screen.findByRole('menuitem', { name: /configure/i })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /^backfill$/i })).not.toBeInTheDocument();
  });

  it('S-1 (round 2) - a stopped backfill on an Off feed does not offer Resume', async () => {
    getDocFeeds.mockResolvedValue({
      feeds: [
        feedItem({
          feed: 'delivery_orders', mode: 'off',
          backfill: {
            id: 'bf-1', status: 'stopped', dryRun: true,
            fromDay: '2023-01-01', toDay: '2026-09-29', nextDay: '2026-01-01',
            daysTotal: 100, daysDone: 10, error: null,
          },
        }),
      ],
      eligibleConnections: [],
    });
    const { DocFeedsTab } = await import('./doc-feeds-tab');
    render(<DocFeedsTab companyId="co-1" />);
    const trigger = await screen.findByRole('button', { name: /actions/i }, { timeout: 5000 });
    await userEvent.click(trigger);
    expect(await screen.findByRole('menuitem', { name: /discard backfill/i })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /resume backfill/i })).not.toBeInTheDocument();
  });
});

describe('a started run (SHARED-SERVICE-3 F1007)', () => {
  it('is followed until it has ended, without a reload', async () => {
    getDocFeeds.mockResolvedValue({ feeds: [feedItem({ mode: 'push', connectionId: 'conn-1' })], eligibleConnections: [] });
    runDocFeed.mockResolvedValue({ jobId: 'job-9' });
    listDocFeedRuns.mockResolvedValue({ data: [], total: 0, page: 0 });
    const { DocFeedsTab } = await import('./doc-feeds-tab');
    const user = userEvent.setup();
    render(<DocFeedsTab companyId="c1" />);
    await user.click((await screen.findAllByRole('button', { name: /actions/i }, { timeout: 5000 }))[0]);
    await user.click(await screen.findByRole('menuitem', { name: 'Run now' }));
    await vi.waitFor(() => expect(runDocFeed).toHaveBeenCalled());
    await act(async () => {});
    getDocFeeds.mockClear();
    listDocFeedRuns.mockResolvedValue({
      data: [{ id: 'r1', jobId: 'job-9', feed: 'delivery_orders', kind: 'poll', finishedAt: '2026-01-31T04:00:00Z' }],
      total: 1,
      page: 0,
    });
    await vi.waitFor(() => expect(getDocFeeds).toHaveBeenCalled(), { timeout: 6_000 });
    expect(listDocFeedRuns).toHaveBeenCalledWith('c1', expect.objectContaining({ feed: 'delivery_orders' }));
  }, 20_000);
});
