'use client';

import { useCallback, useState } from 'react';
import type { LeadKeyCreated } from '@foundryx/lead-capture/types/lead-capture';
import { leadCaptureService } from '@/services/lead-capture-service';

/** Create a gateway key; the answer holds the full key ONCE. */
export function useCreateLeadKey(): { creating: boolean; create: (name: string) => Promise<LeadKeyCreated> } {
  const [creating, setCreating] = useState(false);
  const create = useCallback(async (name: string) => {
    setCreating(true);
    try {
      return await leadCaptureService.createKey(name);
    } finally {
      setCreating(false);
    }
  }, []);
  return { creating, create };
}
