'use client';

import { LeadSources } from '@foundryx/lead-capture/sources/lead-sources';
import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { ChangeHint } from '@/components/platform/change-hint';
import { PageHeader } from '@/components/platform/page-header';
import { useGoogleFormsOffered } from '@/hooks/use-google-forms-offered';
import { useLeadCaptureHost } from '@/hooks/use-lead-capture-host';

/** A source opens its leads. */
const sourceHref = (source: { id: string }) => `/lead-capture/leads?source=${encodeURIComponent(source.id)}`;

/** Lead Capture > Sources. The screen itself is `@foundryx/lead-capture`. */
export default function LeadCaptureSourcesPage() {
  const host = useLeadCaptureHost();
  const googleForms = useGoogleFormsOffered(host.access.manage);
  return (
    <RequirePermission permission="lead_capture.view">
      <Container width="fluid">
        <PageHeader title="Sources" />
        {googleForms && (
          <ChangeHint id="lead-google-forms">New: a Google Form can send its answers here as leads.</ChangeHint>
        )}
        <LeadSources {...host} sourceHref={sourceHref} />
      </Container>
    </RequirePermission>
  );
}
