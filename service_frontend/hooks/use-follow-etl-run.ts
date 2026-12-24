'use client';

import { useCallback, useEffect, useRef } from 'react';
import { ApiError } from '@/lib/api-client';
import { autocountService } from '@/services/autocount-service';

/** Between two reads: soon at first, then calmer. */
function nextRead(elapsedMs: number): number {
  if (elapsedMs < 30_000) return 2_000;
  return elapsedMs < 5 * 60_000 ? 10_000 : 30_000;
}

/** A run ends within its two hours or is cut; after that nobody follows it. */
const FOLLOW_FOR_MS = 2 * 60 * 60_000;
const ENOUGH_RUNS_TO_FIND_IT = 10;

/**
 * With a real worker a started run is not in the history yet. `follow(entityType, jobId)`
 * reads the history until that run has ended and calls `onChange` twice: when the run
 * shows, and when it has ended. A newer `follow`, or leaving the page, stops it.
 */
export function useFollowEtlRun(companyId: string, onChange: () => void) {
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const turn = useRef(0);
  const left = useRef(false);
  const notify = useRef(onChange);
  useEffect(() => {
    notify.current = onChange;
  }, [onChange]);

  const stop = useCallback(() => {
    turn.current += 1;
    clearTimeout(timer.current);
  }, []);
  useEffect(() => stop, [stop, companyId]);
  // Run now may answer only after the page is left.
  useEffect(() => {
    left.current = false;
    return () => {
      left.current = true;
    };
  }, []);

  return useCallback(
    (entityType: string, jobId: string) => {
      stop();
      if (left.current) return;
      const mine = turn.current;
      const started = Date.now();
      let shown = false;
      const later = () => {
        const elapsed = Date.now() - started;
        if (elapsed < FOLLOW_FOR_MS) timer.current = setTimeout(() => void read(), nextRead(elapsed));
      };
      const read = async () => {
        const runs = await autocountService
          .listEtlRuns(companyId, entityType, { page: 0, pageSize: ENOUGH_RUNS_TO_FIND_IT })
          .catch((e: unknown) => (e instanceof ApiError && e.status === 403 ? 'refused' : null));
        // Whoever may not read the history sees none; any other failure is asked again.
        if (turn.current !== mine || runs === 'refused') return;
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
    [companyId, stop],
  );
}
