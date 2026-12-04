'use client';

import { useCallback, useEffect, useState } from 'react';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import type { PlannerCatalogue, PlannerPublicConfig } from '@/types/planner3d-public';

export type PlannerLoad =
  | { status: 'loading' }
  | { status: 'notFound' }
  | { status: 'error' }
  | { status: 'ready'; config: PlannerPublicConfig; catalogue: PlannerCatalogue };

/**
 * Loads the public planner's config and live catalogue (PLANNER-3D-PUBLIC-S1).
 * Every load ends in content, not-found or an error with `retry` (no hang). The
 * catalogue is read fresh each visit, so a newly approved model shows without a deploy.
 */
export function usePlannerPublic(
  company: string,
  service: PlannerPublicService = plannerPublicService,
): { load: PlannerLoad; retry: () => void } {
  const [load, setLoad] = useState<PlannerLoad>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    setLoad({ status: 'loading' });
    (async () => {
      try {
        const config = await service.config(company);
        if (!live) return;
        if (!config) {
          setLoad({ status: 'notFound' });
          return;
        }
        const catalogue = await service.catalogue(company);
        if (live) setLoad({ status: 'ready', config, catalogue });
      } catch {
        if (live) setLoad({ status: 'error' });
      }
    })();
    return () => {
      live = false;
    };
  }, [company, service, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { load, retry };
}
