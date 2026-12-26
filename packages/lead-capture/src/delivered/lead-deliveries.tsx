'use client';

import { useState } from 'react';
import { ResourceList } from '@/components/platform/resource-list';
import { PortalContainerProvider } from '@/components/ui/portal-container';
import { LeadCaptureRoot } from '../context';
import type { LeadCaptureProps } from '../types';
import { useLeadDeliveriesListConfig } from './use-lead-deliveries-list-config';

/** On a touch screen every control of this screen, its menus included, is at least 44 px. */
const TOUCH_TARGETS =
  'pointer-coarse:[&_button]:min-h-11 pointer-coarse:[&_button]:min-w-11 ' +
  'pointer-coarse:[&_input]:min-h-11 pointer-coarse:[&_[role^=menuitem]]:min-h-11 pointer-coarse:[&_[role=option]]:min-h-11 ' +
  // The page buttons no longer fit on one phone line.
  'pointer-coarse:[&_:has(>button>.sr-only)]:flex-wrap pointer-coarse:[&_:has(>button>.sr-only)]:justify-center';

/** The leads the shared service sent to the host, and "Send again"
 * (documentation/plans/lead-capture/delivered-leads-acceptance-criteria.md). */
export function LeadDeliveries(props: LeadCaptureProps) {
  return (
    <LeadCaptureRoot {...props} title={(words) => words.deliveredTitle}>
      <Delivered />
    </LeadCaptureRoot>
  );
}

function Delivered() {
  // Its menus and panels open inside this element, so the touch sizes reach them too.
  const [area, setArea] = useState<HTMLElement | null>(null);
  return (
    <div ref={setArea} className={TOUCH_TARGETS}>
      <PortalContainerProvider value={area}>
        <ResourceList config={useLeadDeliveriesListConfig()} hideHeader restoreFromCtx />
      </PortalContainerProvider>
    </div>
  );
}
