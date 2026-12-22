'use client';

import { useCallback, useState } from 'react';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { ResourceList } from '@/components/platform/resource-list';
import { ChangeScheduleDialog } from './change-schedule-dialog';
import { useScheduledTasksListConfig } from './use-scheduled-tasks-list-config';

export interface ScheduledTasksDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/** The Hub Connector's scheduled tasks: last run, last error, Run now and Change schedule. */
export function ScheduledTasksDialog({ open, onOpenChange }: ScheduledTasksDialogProps) {
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const [listKey, setListKey] = useState(0);
  const openSchedule = useCallback(() => setScheduleOpen(true), []);
  const config = useScheduledTasksListConfig(openSchedule);
  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-w-3xl" aria-describedby={undefined}>
          <DialogHeader>
            <DialogTitle>Scheduled tasks</DialogTitle>
          </DialogHeader>
          <DialogBody>{open && <ResourceList key={listKey} config={config} hideHeader />}</DialogBody>
        </DialogContent>
      </Dialog>
      <ChangeScheduleDialog
        open={scheduleOpen}
        onOpenChange={setScheduleOpen}
        onSaved={() => setListKey((k) => k + 1)}
      />
    </>
  );
}
