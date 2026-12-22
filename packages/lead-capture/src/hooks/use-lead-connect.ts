'use client';

/**
 * Opens the hosted setup page in a popup from a single-use address and reports
 * its `lead-capture:done` / `lead-capture:closed` message. A message counts
 * only when it comes from that popup AND from the address's own origin.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { leadCaptureErrorMessage } from '../lib/errors';
import { DEFAULT_MESSAGES } from '../messages';
import type { ConnectInput, ConnectResult, LeadCaptureAdapter } from '../types';

export function useLeadConnect(
  adapter: LeadCaptureAdapter,
  onFinished: (result: ConnectResult) => void,
  failedText: string = DEFAULT_MESSAGES.openSetupFailed,
): { open: (input?: ConnectInput) => Promise<void>; opening: boolean; error: string | null } {
  const finished = useRef(onFinished);
  finished.current = onFinished;
  const popupRef = useRef<{ window: Window; origin: string } | null>(null);
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const popup = popupRef.current;
      if (!popup || event.source !== popup.window || event.origin !== popup.origin) return;
      const data = event.data as { type?: unknown; sourceId?: unknown } | null;
      if (data?.type !== 'lead-capture:done' && data?.type !== 'lead-capture:closed') return;
      finished.current({
        sourceId: typeof data.sourceId === 'string' ? data.sourceId : null,
        finished: data.type === 'lead-capture:done',
      });
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, []);

  const open = useCallback(
    async (input: ConnectInput = {}) => {
      // Open first (a popup must start inside the click), then point it at the address.
      const popup = window.open('', 'lead_capture_wizard', 'popup,width=720,height=860');
      setOpening(true);
      setError(null);
      try {
        const { url } = await adapter.createConnectSession({ ...input, returnOrigin: window.location.origin });
        const target = new URL(url, window.location.href);
        if (target.protocol !== 'https:' && target.protocol !== 'http:') throw new Error('Not a web address.');
        if (popup) {
          popupRef.current = { window: popup, origin: target.origin };
          popup.location.href = target.href;
        } else {
          window.location.href = target.href;
        }
      } catch (err) {
        popup?.close();
        setError(leadCaptureErrorMessage(err, failedText));
      } finally {
        setOpening(false);
      }
    },
    [adapter, failedText],
  );

  return { open, opening, error };
}
