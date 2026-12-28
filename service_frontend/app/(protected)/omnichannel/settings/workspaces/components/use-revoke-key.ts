'use client';

import { useCallback, useRef, useState } from 'react';
import { toast } from '@/lib/toast';
import { apiKeysService } from '@/services/api-keys-service';
import type { ApiKeyItem, KeyMadeItems, RevokeKeyChoice } from '@/types/api-keys';
import type { RevokePark } from './use-api-key-list';

function hasItems(items: KeyMadeItems): boolean {
  const { unknownKey, ...made } = items;
  return [made.outgoingWebhooks, made.incomingWebhooks, made.automations]
    .concat(unknownKey.outgoingWebhooks, unknownKey.incomingWebhooks)
    .some((list) => list.length > 0);
}

interface Revoking {
  key: ApiKeyItem;
  items: KeyMadeItems;
  park: RevokePark;
}

/**
 * Revoke with a choice (#527): loads what was made with the key, then either
 * opens the dialog (`revoking`) or, when there is nothing to choose, revokes.
 */
export function useRevokeKey(workspaceId: string) {
  const [revoking, setRevoking] = useState<Revoking | null>(null);
  const latest = useRef(0);

  const start = useCallback(
    async (key: ApiKeyItem, park: RevokePark) => {
      // Only the answer for the latest click counts.
      const click = ++latest.current;
      let items: KeyMadeItems;
      try {
        items = await apiKeysService.madeItems(workspaceId, key.id);
      } catch {
        if (click !== latest.current) return;
        toast.error('The key was not revoked. Its webhooks and automations could not be loaded.');
        return;
      }
      if (click !== latest.current) return;
      if (hasItems(items)) setRevoking({ key, items, park });
      else await park();
    },
    [workspaceId],
  );

  const cancel = useCallback(() => setRevoking(null), []);

  const confirm = (choice: RevokeKeyChoice) => {
    setRevoking(null);
    void revoking?.park({ ...choice, pauseEndpoints: choice.switchOff });
  };

  return { revoking, start, cancel, confirm };
}
