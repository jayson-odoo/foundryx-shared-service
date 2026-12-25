'use client';

import { useCallback, useEffect, useState } from 'react';
import { preferencesService } from '@/services/preferences-service';

const CLOSED = 'closed';

/**
 * A one-time "what changed" line: open until this person closes it, on any browser
 * (kept with their view preferences under `hint-<id>`). Nothing shows while it loads.
 */
export function useChangeHint(id: string): { open: boolean; close: () => void } {
  const [open, setOpen] = useState(false);
  const key = `hint-${id}`;

  useEffect(() => {
    let active = true;
    void preferencesService.get(key).then((prefs) => {
      if (active) setOpen(!prefs?.hidden.includes(CLOSED));
    });
    return () => {
      active = false;
    };
  }, [key]);

  const close = useCallback(() => {
    setOpen(false);
    void preferencesService.save(key, { order: [], widths: {}, hidden: [CLOSED] });
  }, [key]);

  return { open, close };
}
