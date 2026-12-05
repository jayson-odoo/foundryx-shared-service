'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import type { PlannerEditKey, PlannerRender, PlannerRenderResult } from '@/types/planner3d-public';

export const RENDER_MESSAGES = {
  limit: 'No more pictures for this design right now.',
  failed: 'The picture could not be made.',
  error: 'Something went wrong.',
} as const;

export type PlannerRenderState =
  | { kind: 'idle' }
  | { kind: 'running'; previous: PlannerRender | null }
  | { kind: 'done'; render: PlannerRender }
  | { kind: 'failed'; message: string; previous: PlannerRender | null }
  /** The company has no renders (409 renders_unavailable): the render block hides. */
  | { kind: 'unavailable' };

export interface PlannerRenderOptions {
  pollMs?: number;
  maxMs?: number;
}

const POLL_MS = 3000;
/** The longest wait between polls after a 429 on the poll. */
const MAX_POLL_MS = 10_000;
const MAX_MS = 180_000;

/**
 * Render after Save (PLANNER-3D-PUB-S5): starts a render of the hero view of the design this
 * page just saved, polls it every ~3 s while queued or running (backing off up to 10 s after a 429 on the poll) (stopped on unmount, given up
 * after ~3 minutes) and ends in the picture or a plain message. Never throws.
 */
export function usePlannerRender(
  company: string,
  edit: PlannerEditKey | null,
  service: PlannerPublicService = plannerPublicService,
  { pollMs = POLL_MS, maxMs = MAX_MS }: PlannerRenderOptions = {},
): { state: PlannerRenderState; start: (prompt: string) => Promise<void> } {
  const [state, setState] = useState<PlannerRenderState>({ kind: 'idle' });
  // Each start (and the unmount) bumps the run; an older run's answers and timers are dropped.
  const run = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const last = useRef<PlannerRender | null>(null);

  const stop = useCallback(() => {
    run.current += 1;
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }, []);

  useEffect(() => stop, [stop]);

  const start = useCallback(
    async (prompt: string) => {
      stop();
      const mine = run.current;
      const previous = last.current;
      const fail = (message: string) => setState({ kind: 'failed', message, previous });
      if (!edit) {
        fail(RENDER_MESSAGES.error);
        return;
      }
      setState({ kind: 'running', previous });
      const startedAt = Date.now();

      const settle = (result: PlannerRenderResult): boolean => {
        if (mine !== run.current) return true;
        if (!result.ok) {
          if (result.kind === 'unavailable') setState({ kind: 'unavailable' });
          else fail(result.kind === 'limit' ? RENDER_MESSAGES.limit : RENDER_MESSAGES.error);
          return true;
        }
        const { render } = result;
        if (render.status === 'succeeded') {
          last.current = render;
          setState({ kind: 'done', render });
          return true;
        }
        if (render.status === 'failed' || render.status === 'cancelled') {
          fail(RENDER_MESSAGES.failed);
          return true;
        }
        if (Date.now() - startedAt >= maxMs) {
          fail(RENDER_MESSAGES.failed);
          return true;
        }
        return false;
      };

      const first = await service.startRender(company, edit, { view: 'hero', prompt });
      if (settle(first) || !first.ok) return;
      const jobId = first.render.jobId;

      const poll = (wait: number) => {
        timer.current = setTimeout(async () => {
          timer.current = null;
          if (mine !== run.current) return;
          const next = await service.render(company, edit, jobId);
          if (!next.ok && next.kind === 'busy') {
            if (mine !== run.current) return;
            if (Date.now() - startedAt >= maxMs) {
              fail(RENDER_MESSAGES.failed);
              return;
            }
            poll(Math.min(wait * 2, Math.max(MAX_POLL_MS, pollMs)));
            return;
          }
          if (!settle(next)) poll(pollMs);
        }, wait);
      };
      poll(pollMs);
    },
    [company, edit, service, stop, pollMs, maxMs],
  );

  return { state, start };
}
