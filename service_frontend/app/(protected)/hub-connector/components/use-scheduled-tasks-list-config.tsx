'use client';

import {
  makeRunTaskAction,
  useScheduledTasksListConfig as useSharedScheduledTasksListConfig,
  type ScheduledTaskSource,
} from '@/components/platform/scheduled-tasks';
import type { ResourceListConfig } from '@/components/platform/resource-list';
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

/** Scheduled tasks inside the hubs gear dialog. */
export function useScheduledTasksListConfig(): ResourceListConfig<ScheduledTask> {
  return useSharedScheduledTasksListConfig(HUB_TASK_SOURCE);
}
