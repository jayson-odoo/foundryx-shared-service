'use client';

import { useBusy, useLoad, type LoadState } from '@foundryx/lead-capture/hooks/use-lead-capture';
import { leadCaptureService } from '@/services/lead-capture-service';
import type { LeadCleanUp } from '@/types/lead-clean-up';

/** The company's rule for deleting old lead data: this app's own card, not a package screen. */
export function useLeadCleanUp(): LoadState<LeadCleanUp> & {
  saving: boolean;
  save: (enabled: boolean, days: number) => Promise<LeadCleanUp>;
} {
  const state = useLoad(leadCaptureService.getCleanUp, 'Could not load the lead data setting.');
  const { busy, run } = useBusy(leadCaptureService.saveCleanUp);
  return { ...state, saving: busy, save: run };
}
