'use client';

import { useCallback, useEffect, useRef } from 'react';
import { ApiError } from '@/lib/api-client';
import { autocountService } from '@/services/autocount-service';
import type { DocFeedKey } from '@/types/autocount';

/** Between two reads: soon at first, then calmer. */
function nextRead(elapsedMs: number): number {
  if (elapsedMs < 30_000) return 2_000;
  return elapsedMs < 5 * 60_000 ? 10_000 : 30_000;
}

/** A run ends within its two hours or is cut; after that nobody follows it. */
const FOLLOW_FOR_MS = 2 * 60 * 60_000;
const ENOUGH_RUNS_TO_FIND_IT = 10;

interface FollowedRun {
  jobId?: string | null;
  finishedAt?: string | null;
}
type ReadRuns = (companyId: string, key: string) => Promise<{ data: FollowedRun[] }>;

const NEWEST = { page: 0, pageSize: ENOUGH_RUNS_TO_FIND_IT };
const readTaskRuns: ReadRuns = (companyId, entityType) => autocountService.listEtlRuns(companyId, entityType, NEWEST);
/** A document feed's runs, for `useFollowEtlRun`. */
export const readDocFeedRuns: ReadRuns = (companyId, feed) =>
  autocountService.listDocFeedRuns(companyId, { feed: feed as DocFeedKey, ...NEWEST });

/**
 * With a real worker a started run is not in the history yet. `follow(key, jobId)`
 * reads the history until that run has ended and calls `onChange` twice: when the run
 * shows, and when it has ended. A newer `follow` of the same key (an entity, or a feed
 * with `readDocFeedRuns`), or leaving the page, stops it.
 */
export function useFollowEtlRun(companyId: string, onChange: () => void, readRuns: ReadRuns = readTaskRuns) {
  const following = useRef(new Map<string, { timer?: ReturnType<typeof setTimeout> }>());
  const left = useRef(false);
  const notify = useRef(onChange);
  useEffect(() => {
    notify.current = onChange;
  }, [onChange]);

  const stop = useCallback((key: string) => {
    clearTimeout(following.current.get(key)?.timer);
    following.current.delete(key);
  }, []);
  useEffect(() => {
    const runs = following.current;
    return () => Array.from(runs.keys()).forEach(stop);
  }, [stop, companyId]);
  // Run now may answer only after the page is left.
  useEffect(() => {
    left.current = false;
    return () => {
      left.current = true;
    };
  }, []);

  return useCallback(
    (key: string, jobId: string) => {
      stop(key);
      if (left.current) return;
      const mine: { timer?: ReturnType<typeof setTimeout> } = {};
      following.current.set(key, mine);
      const started = Date.now();
      let shown = false;
      const later = () => {
        const elapsed = Date.now() - started;
        if (elapsed < FOLLOW_FOR_MS) mine.timer = setTimeout(() => void read(), nextRead(elapsed));
      };
      const read = async () => {
        const runs = await readRuns(companyId, key).catch((e: unknown) =>
          e instanceof ApiError && e.status === 403 ? 'refused' : null,
        );
        // Whoever may not read the history sees none; any other failure is asked again.
        if (following.current.get(key) !== mine || runs === 'refused') return;
        const run = runs?.data.find((r) => r.jobId === jobId);
        if (run?.finishedAt) {
          notify.current();
          return;
        }
        if (run && !shown) {
          shown = true;
          notify.current();
        }
        later();
      };
      later();
    },
    [companyId, readRuns, stop],
  );
}
