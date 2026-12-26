import { CircleStop, FileText } from 'lucide-react';
import type { ResourceAction } from '@/components/platform/resource-list';
import type { Planner3dJobRow, Planner3dJobScope } from '@/types/planner3d';

/** Cancel job, on the row and the job page. The operator view of every tenant only looks. */
export function cancelJobActions<T extends Planner3dJobRow>(scope: Planner3dJobScope): ResourceAction<T>[] {
  if (scope === 'platform') return [];
  return [
    {
      id: 'cancel',
      label: 'Cancel job',
      icon: CircleStop,
      tone: 'destructive',
      permission: 'planner3d.jobs.manage',
      surfaces: { row: true, form: true },
      isVisible: (rows) => rows.length === 1 && ['queued', 'running'].includes(rows[0].status),
      deferred: { actionKey: 'planner3d_jobs.cancel', entityType: 'planner3d_job' },
    },
  ];
}

/** The row's Error is one line; this shows all of it. The job page shows it in full already. */
export function viewErrorAction(onView: (job: Planner3dJobRow) => void): ResourceAction<Planner3dJobRow> {
  return {
    id: 'view-error',
    label: 'View full text',
    icon: FileText,
    surfaces: { row: true },
    isVisible: (rows) => rows.length === 1 && rows[0].error !== null,
    run: ([job]) => onView(job),
  };
}
