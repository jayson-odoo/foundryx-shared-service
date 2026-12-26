'use client';

import { ResourceList } from '@/components/platform/resource-list';
import { LeadCaptureRoot } from '../context';
import type { LeadCaptureProps } from '../types';
import { useDeliveredLeadsListConfig } from './use-delivered-leads-list-config';

/** The leads the shared service sent to the host, and "Send again"
 * (documentation/plans/lead-capture/delivered-leads-acceptance-criteria.md). */
export function DeliveredLeads(props: LeadCaptureProps) {
  return (
    <LeadCaptureRoot {...props} title={(words) => words.deliveredTitle}>
      <Delivered />
    </LeadCaptureRoot>
  );
}

function Delivered() {
  return <ResourceList config={useDeliveredLeadsListConfig()} hideHeader />;
}
