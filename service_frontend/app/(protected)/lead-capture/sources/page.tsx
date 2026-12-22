'use client';

import { LeadSources } from '@foundryx/lead-capture/sources/lead-sources';
import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { PageHeader } from '@/components/platform/page-header';
import { useLeadCaptureHost } from '@/hooks/use-lead-capture-host';

/** A source opens its leads. */
const sourceHref = (source: { id: string }) => `/lead-capture/leads?source=${encodeURIComponent(source.id)}`;

/** Lead Capture > Sources. The screen itself is `@foundryx/lead-capture`. */
export default function LeadCaptureSourcesPage() {
  const host = useLeadCaptureHost();
  return (
    <RequirePermission permission="lead_capture.view">
      <Container width="fluid">
        <PageHeader title="Sources" />
        <LeadSources {...host} sourceHref={sourceHref} />
      </Container>
    </RequirePermission>
  );
}
