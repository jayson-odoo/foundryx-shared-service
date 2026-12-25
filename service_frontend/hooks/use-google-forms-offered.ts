'use client';

import { useEffect, useState } from 'react';
import { leadCaptureSourcesService } from '@/services/lead-capture-sources-service';

/** True once Google Forms is among the channels this person can connect. A
 * failed read stays false: it only decides a one-time hint. */
export function useGoogleFormsOffered(canConnect: boolean): boolean {
  const [offered, setOffered] = useState(false);
  useEffect(() => {
    if (!canConnect) return;
    let alive = true;
    leadCaptureSourcesService
      .channels()
      .then((keys) => {
        if (alive) setOffered(keys.includes('google_forms'));
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [canConnect]);
  return offered;
}
