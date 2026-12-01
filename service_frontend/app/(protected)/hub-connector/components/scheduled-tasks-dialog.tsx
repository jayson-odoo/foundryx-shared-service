'use client';

import { ScheduledTasksDialog as SharedScheduledTasksDialog } from '@/components/platform/scheduled-tasks';
import { HUB_TASK_SOURCE } from './use-scheduled-tasks-list-config';

export interface ScheduledTasksDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/** The Hub Connector's scheduled tasks: last run, last error and Run now. */
export function ScheduledTasksDialog({ open, onOpenChange }: ScheduledTasksDialogProps) {
  return <SharedScheduledTasksDialog open={open} onOpenChange={onOpenChange} source={HUB_TASK_SOURCE} />;
}
