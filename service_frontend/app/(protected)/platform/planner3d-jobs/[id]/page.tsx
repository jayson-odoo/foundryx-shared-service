'use client';

import { useParams } from 'next/navigation';
import { RequirePermission } from '@/components/common/require-permission';
import { JobDetailView } from '../../../planner3d/jobs/components/job-detail-view';

export default function PlatformPlanner3dJobDetailPage() {
  const params = useParams();
  return (
    <RequirePermission permission="tenants.read">
      <JobDetailView scope="platform" jobId={String(params.id)} />
    </RequirePermission>
  );
}
