'use client';

import { useCallback, useEffect, useRef } from 'react';
import { loadEditKey, storeEditKey } from '@/lib/planner3d/storage';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import type { PlannerEditKey, PlannerSaveInput, PlannerSaveResult } from '@/types/planner3d-public';

/**
 * Save for the public planner (PLANNER-3D-PUB-S3). The first Save makes a design; later
 * Saves from this browser update it with the edit token kept here. A design opened
 * through someone else's share link has no token in this browser, so its first Save
 * makes a new design (contract 7.3). After a Save the address bar is moved to the saved
 * design's link (no reload), so a reload keeps saving the same design.
 */
function followLink(shareUrl: string): void {
  try {
    const url = new URL(shareUrl, window.location.href);
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}`);
  } catch {
    // An odd link only means a reload opens the room from this browser's copy.
  }
}

export function usePlannerSave(
  company: string,
  sharedId: string | null,
  service: PlannerPublicService = plannerPublicService,
): { save: (input: PlannerSaveInput) => Promise<PlannerSaveResult> } {
  const key = useRef<PlannerEditKey | null>(null);

  useEffect(() => {
    const stored = loadEditKey(company);
    key.current = stored && (sharedId === null || stored.designId === sharedId) ? stored : null;
  }, [company, sharedId]);

  const save = useCallback(
    async (input: PlannerSaveInput) => {
      let result = await service.saveDesign(company, input, key.current);
      if (!result.ok && result.kind === 'gone' && key.current) {
        // The kept design is gone (or its token no longer matches): save as a new design.
        key.current = null;
        result = await service.saveDesign(company, input, null);
      }
      if (result.ok) {
        key.current = { designId: result.saved.designId, editToken: result.saved.editToken };
        storeEditKey(company, key.current);
        followLink(result.saved.shareUrl);
      }
      return result;
    },
    [company, service],
  );

  return { save };
}
