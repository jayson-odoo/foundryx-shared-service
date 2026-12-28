'use client';

import { LeadDelivery } from '@foundryx/lead-capture/delivery/lead-delivery';
import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { PageHeader } from '@/components/platform/page-header';
import { useLeadCaptureHost } from '@/hooks/use-lead-capture-host';

/** Lead Capture > Delivery. The screen itself is `@foundryx/lead-capture`. */
export default function LeadCaptureDeliveryPage() {
  const host = useLeadCaptureHost();
  return (
    <RequirePermission permission="lead_capture.view">
      <Container width="fluid">
        <PageHeader />
        <LeadDelivery {...host} />
      </Container>
    </RequirePermission>
  );
}
