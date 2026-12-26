'use client';

import { useState } from 'react';
import { Container } from '@/components/common/container';
import { ResourceList } from '@/components/platform/resource-list';
import type { Planner3dJobRow, Planner3dJobScope } from '@/types/planner3d';
import { JobErrorDialog } from './job-error-dialog';
import { usePlanner3dJobList } from './use-planner3d-job-list';

/** The Jobs list of one tenant, or of every tenant for the operator. */
export function JobsList({ scope }: { scope: Planner3dJobScope }) {
  const [viewing, setViewing] = useState<Planner3dJobRow | null>(null);
  const config = usePlanner3dJobList(scope, setViewing);
  return (
    <Container width="fluid">
      <ResourceList config={config} restoreFromCtx />
      <JobErrorDialog job={viewing} onClose={() => setViewing(null)} />
    </Container>
  );
}
