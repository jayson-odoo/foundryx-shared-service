'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { samePerson } from '@/lib/planner3d/save';
import { storeOwnDesignId } from '@/lib/planner3d/storage';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import type {
  PlannerEditKey,
  PlannerPerson,
  PlannerSaveInput,
  PlannerSaveResult,
  PlannerViewCapture,
} from '@/types/planner3d-public';

function followLink(shareUrl: string): void {
  try {
    const url = new URL(shareUrl, window.location.href);
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}`);
  } catch {
    // An odd link only means a reload opens the room from this browser's copy.
  }
}

/**
 * Save for the public planner (PLANNER-3D-PUB-S3). The first Save makes a design. Saving
 * again updates it only when the SAME person saves again on this page (the person is held
 * in memory only, never in the browser's storage): a showroom tablet is shared, so another
 * visitor, or anyone after a reload, makes a new design and never overwrites an earlier
 * visitor's lead. A design opened through a share link saves as a new design (contract 7.3).
 * After a Save the address bar is moved to the saved design's link (no reload).
 */
export function usePlannerSave(
  company: string,
  service: PlannerPublicService = plannerPublicService,
): {
  save: (input: PlannerSaveInput, captures?: PlannerViewCapture[] | null) => Promise<PlannerSaveResult>;
  /** The design saved on this page (for the render after Save, S5); memory only. */
  editKey: PlannerEditKey | null;
} {
  // The design saved on this page and who saved it; memory only.
  const key = useRef<PlannerEditKey | null>(null);
  const savedBy = useRef<PlannerPerson | null>(null);
  const [editKey, setEditKey] = useState<PlannerEditKey | null>(null);

  useEffect(() => {
    key.current = null;
    savedBy.current = null;
    setEditKey(null);
  }, [company]);

  const save = useCallback(
    async (input: PlannerSaveInput, captures: PlannerViewCapture[] | null = null) => {
      if (savedBy.current && !samePerson(savedBy.current, input.person)) key.current = null;
      let result = await service.saveDesign(company, input, key.current, captures);
      if (!result.ok && result.kind === 'gone' && key.current) {
        // The kept design is gone (or its token no longer matches): save as a new design.
        key.current = null;
        result = await service.saveDesign(company, input, null, captures);
      }
      if (result.ok) {
        key.current = { designId: result.saved.designId, editToken: result.saved.editToken };
        setEditKey(key.current);
        savedBy.current = { ...input.person };
        storeOwnDesignId(company, result.saved.designId);
        followLink(result.saved.shareUrl);
      }
      return result;
    },
    [company, service],
  );

  return { save, editKey };
}
