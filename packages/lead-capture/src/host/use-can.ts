import { useMemo } from 'react';
import type { UseCanResult } from '@/hooks/use-can';
import { useHost } from './host-context';

/** The host says who may view and who may set up; nothing else is asked. */
export function useCan(): UseCanResult {
  const { view, manage } = useHost().access;
  return useMemo(
    () => ({
      ready: true,
      permissions: new Set<string>(),
      can: (key: string) => (key === 'lead_capture.view' ? view : key === 'lead_capture.manage' && manage),
    }),
    [view, manage],
  );
}
