'use client';

import { useMemo } from 'react';
import { useBusy, useLoad, type LoadState } from '@foundryx/lead-capture/hooks/use-lead-capture';
import { leadCaptureErrorMessage } from '@foundryx/lead-capture/lib/errors';
import type { ScheduledTaskSource } from '@/components/platform/scheduled-tasks';
import { leadCaptureService } from '@/services/lead-capture-service';
import type { LeadCleanUp } from '@/types/lead-clean-up';
import type { HistoryEntry } from '@/types/record-history';

/** The company's rule for deleting old lead data: this app's own card, not a package screen. */
export function useLeadCleanUp(): LoadState<LeadCleanUp> & {
  saving: boolean;
  save: (enabled: boolean, days: number) => Promise<LeadCleanUp>;
  loadHistory: () => Promise<HistoryEntry[]>;
  /** Lead Capture's scheduled tasks; a run loads the setting's counts again. */
  tasks: ScheduledTaskSource;
} {
  const state = useLoad(leadCaptureService.getCleanUp, 'Could not load the lead data setting.');
  const { busy, run } = useBusy(leadCaptureService.saveCleanUp);
  const { reload } = state;
  const tasks = useMemo<ScheduledTaskSource>(
    () => ({
      viewKey: 'lead-capture.scheduled-tasks',
      managePermission: 'lead_capture.manage',
      list: leadCaptureService.listScheduledTasks,
      run: async (key) => {
        try {
          return await leadCaptureService.runScheduledTask(key);
        } finally {
          reload();
        }
      },
      errorMessage: leadCaptureErrorMessage,
    }),
    [reload],
  );
  return { ...state, saving: busy, save: run, loadHistory: leadCaptureService.getCleanUpHistory, tasks };
}
