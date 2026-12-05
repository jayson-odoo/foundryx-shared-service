'use client';

import { useCallback, useEffect, useState } from 'react';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import { readDesign } from '@/lib/planner3d/storage';
import type { Design } from '@/lib/planner3d/room';
import type { PlannerCatalogue, PlannerPublicConfig } from '@/types/planner3d-public';

/** A saved design opened through its share link (PLANNER-3D-PUB-S3). */
export interface PlannerSharedOpen {
  designId: string;
  ref: string | null;
  design: Design;
}

export type PlannerLoad =
  | { status: 'loading' }
  | { status: 'notFound' }
  | { status: 'error' }
  | { status: 'ready'; config: PlannerPublicConfig; catalogue: PlannerCatalogue; shared: PlannerSharedOpen | null };

/**
 * Loads the public planner's config and live catalogue (PLANNER-3D-PUBLIC-S1).
 * Every load ends in content, not-found or an error with `retry` (no hang). The
 * catalogue is read fresh each visit, so a newly approved model shows without a deploy.
 */
export function usePlannerPublic(
  company: string,
  designId: string | null = null,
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
        const [catalogue, saved] = await Promise.all([
          service.catalogue(company),
          designId ? service.design(company, designId) : Promise.resolve(null),
        ]);
        if (!live) return;
        let shared: PlannerSharedOpen | null = null;
        if (designId) {
          // An unknown or unreadable design shows the same not-found page as an unknown code.
          const design = saved ? readDesign(saved.scene) : null;
          if (!saved || !design) {
            setLoad({ status: 'notFound' });
            return;
          }
          shared = { designId: saved.designId, ref: saved.ref, design };
        }
        setLoad({ status: 'ready', config, catalogue, shared });
      } catch {
        if (live) setLoad({ status: 'error' });
      }
    })();
    return () => {
      live = false;
    };
  }, [company, designId, service, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { load, retry };
}
