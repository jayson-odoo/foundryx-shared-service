'use client';

import { RequirePermission } from '@/components/common/require-permission';
import { JobsList } from './components/jobs-list';

/** 3D Planner > Jobs (SS-PLANNER3D-JOBS-LIST): this tenant's jobs. */
export default function Planner3dJobsPage() {
  return (
    <RequirePermission permission="planner3d.jobs.read">
      <JobsList scope="tenant" />
    </RequirePermission>
  );
}
