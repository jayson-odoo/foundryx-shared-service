'use client';

import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { ResourceList } from '@/components/platform/resource-list';
import { usePlanner3dJobList } from '../../planner3d/jobs/components/use-planner3d-job-list';

/** Platform > 3D Planner jobs (SS-PLANNER3D-JOBS-LIST): every tenant's jobs, read-only. */
export default function PlatformPlanner3dJobsPage() {
  const config = usePlanner3dJobList('platform');
  return (
    <RequirePermission permission="tenants.read">
      <Container width="fluid">
        <ResourceList config={config} restoreFromCtx />
      </Container>
    </RequirePermission>
  );
}
