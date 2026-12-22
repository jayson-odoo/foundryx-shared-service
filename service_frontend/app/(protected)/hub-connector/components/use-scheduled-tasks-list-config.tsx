'use client';

import { useMemo } from 'react';
import { CalendarClock } from 'lucide-react';
import {
  makeRunTaskAction,
  useScheduledTasksListConfig as useSharedScheduledTasksListConfig,
  type ScheduledTaskSource,
} from '@/components/platform/scheduled-tasks';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { hubConnectorErrorMessage } from '@/hooks/use-hub-connector';
import { hubConnectorService } from '@/services/hub-connector-service';
import type { ScheduledTask } from '@/types/hub-connector';
import { HUB_MANAGE } from './hub-meta';

/** The Hub Connector's tasks, through the shared Scheduled tasks list. */
export const HUB_TASK_SOURCE: ScheduledTaskSource = {
  viewKey: 'hub-connector.scheduled-tasks',
  managePermission: HUB_MANAGE,
  list: () => hubConnectorService.listScheduledTasks(),
  run: (key) => hubConnectorService.runScheduledTask(key),
  errorMessage: hubConnectorErrorMessage,
};

/** Run one task now: toast the outcome, then reload the list. */
export const RUN_TASK_ACTION = makeRunTaskAction(HUB_TASK_SOURCE);

/** The task whose interval a person may change (the CRM stock sync). */
export const CONFIGURABLE_TASK = 'crm-sync';

/** "Change schedule" on the CRM stock sync row: opens the interval dialog. */
export function changeScheduleAction(open: () => void): ResourceAction<ScheduledTask> {
  return {
    id: 'change-schedule',
    label: 'Change schedule',
    icon: CalendarClock,
    permission: HUB_MANAGE,
    surfaces: { row: true },
    isVisible: (rows) => rows.length === 1 && rows[0].key === CONFIGURABLE_TASK,
    run: () => open(),
  };
}

/** Scheduled tasks inside the hubs gear dialog: Run now + Change schedule. */
export function useScheduledTasksListConfig(onChangeSchedule: () => void): ResourceListConfig<ScheduledTask> {
  const extra = useMemo(() => [changeScheduleAction(onChangeSchedule)], [onChangeSchedule]);
  return useSharedScheduledTasksListConfig(HUB_TASK_SOURCE, extra);
}
