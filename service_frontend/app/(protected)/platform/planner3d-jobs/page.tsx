'use client';

import { RequirePermission } from '@/components/common/require-permission';
import { JobsList } from '../../planner3d/jobs/components/jobs-list';

/** Platform > 3D Planner jobs (SS-PLANNER3D-JOBS-LIST): every tenant's jobs, read-only. */
export default function PlatformPlanner3dJobsPage() {
  return (
    <RequirePermission permission="tenants.read">
      <JobsList scope="platform" />
    </RequirePermission>
  );
}
