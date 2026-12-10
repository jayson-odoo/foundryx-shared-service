'use client';

import { useParams } from 'next/navigation';
import { RequirePermission } from '@/components/common/require-permission';
import { JobDetailView } from '../components/job-detail-view';

export default function Planner3dJobDetailPage() {
  const params = useParams();
  return (
    <RequirePermission permission="planner3d.jobs.read">
      <JobDetailView scope="tenant" jobId={String(params.id)} />
    </RequirePermission>
  );
}
