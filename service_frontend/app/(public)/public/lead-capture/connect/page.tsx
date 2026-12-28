'use client';

import { LeadConnectWizard } from '@foundryx/lead-capture/wizard/lead-connect-wizard';
import { leadCaptureWizardService } from '@/services/lead-capture-wizard-service';

/** Hosted "Connect a lead source" page (plan 64 L-C), opened from a single-use address. */
export default function LeadCaptureConnectPage() {
  return <LeadConnectWizard calls={leadCaptureWizardService} />;
}
