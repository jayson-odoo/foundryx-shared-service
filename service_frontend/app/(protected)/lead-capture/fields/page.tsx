'use client';

import { LeadFields } from '@foundryx/lead-capture/fields/lead-fields';
import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { PageHeader } from '@/components/platform/page-header';
import { useLeadCaptureHost } from '@/hooks/use-lead-capture-host';
import { CleanUpCard } from './components/clean-up-card';

/** Lead Capture > Fields. The screen itself is `@foundryx/lead-capture`. */
export default function LeadCaptureFieldsPage() {
  const host = useLeadCaptureHost();
  return (
    <RequirePermission permission="lead_capture.view">
      <Container width="fluid">
        <PageHeader />
        <div className="flex flex-col gap-5">
          <LeadFields {...host} />
          <CleanUpCard canManage={host.access.manage} />
        </div>
      </Container>
    </RequirePermission>
  );
}
