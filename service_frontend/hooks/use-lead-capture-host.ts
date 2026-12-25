'use client';

import { useMemo } from 'react';
import type { LeadCaptureRootProps } from '@foundryx/lead-capture/context';
import { useCan } from '@/hooks/use-can';
import { staffLeadCaptureAdapter } from '@/services/lead-capture-adapter';

/** The options every `@foundryx/lead-capture` screen gets in this app. The
 * page around it draws the title and checks `lead_capture.view`. */
export function useLeadCaptureHost(): Pick<LeadCaptureRootProps, 'adapter' | 'access' | 'hideHeader'> {
  const { can } = useCan();
  const manage = can('lead_capture.manage');
  return useMemo(
    () => ({ adapter: staffLeadCaptureAdapter, access: { view: true, manage }, hideHeader: true }),
    [manage],
  );
}
