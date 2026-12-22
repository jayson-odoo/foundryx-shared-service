'use client';

import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { ResourceList } from '@/components/platform/resource-list';
import { usePlanner3dJobList } from './components/use-planner3d-job-list';

/** 3D Planner > Jobs (SS-PLANNER3D-JOBS-LIST): this tenant's jobs, read-only. */
export default function Planner3dJobsPage() {
  const config = usePlanner3dJobList('tenant');
  return (
    <RequirePermission permission="planner3d.jobs.read">
      <Container width="fluid">
        <ResourceList config={config} restoreFromCtx />
      </Container>
    </RequirePermission>
  );
}
