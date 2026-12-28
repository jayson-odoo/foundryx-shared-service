'use client';

import { useEffect, useState } from 'react';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { useFx } from '@/hooks/use-fx';
import type { KeyMadeItems, RevokeKeyChoice } from '@/types/api-keys';
import { FxRevokeApiKeyDialog } from './fx-revoke-api-key-dialog';
import { DEFAULT_REVOKE_CHOICE, KeyMadeItemsChoice, madeItemsLine } from './key-made-items';

export interface RevokeApiKeyDialogProps {
  /** The key being revoked; null while closed. Another key starts with fresh ticks. */
  keyId: string | null;
  keyName: string | null;
  /** What was made with it; null while closed. */
  items: KeyMadeItems | null;
  onConfirm: (choice: RevokeKeyChoice) => void;
  onCancel: () => void;
}

/**
 * Revoke choice for a key that made webhooks or automations: switch them off
 * too (on by default) or leave them running, e.g. during a key rotation.
 */
export function RevokeApiKeyDialog(props: RevokeApiKeyDialogProps) {
  return useFx() ? <FxRevokeApiKeyDialog {...props} /> : <RevokeApiKeyDialogLegacy {...props} />;
}

function RevokeApiKeyDialogLegacy({
  keyId,
  keyName,
  items,
  onConfirm,
  onCancel,
}: RevokeApiKeyDialogProps) {
  const [choice, setChoice] = useState(DEFAULT_REVOKE_CHOICE);
  const open = keyId !== null;

  useEffect(() => {
    if (keyId !== null) setChoice(DEFAULT_REVOKE_CHOICE);
  }, [keyId]);

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onCancel()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle className="line-clamp-2 break-all pe-8" title={`Revoke ${keyName ?? ''}`}>
            Revoke {keyName}
          </DialogTitle>
          <DialogDescription>{items && madeItemsLine(items)}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          {items && <KeyMadeItemsChoice items={items} choice={choice} onChange={setChoice} />}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onCancel}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => onConfirm(choice)}>
            Revoke
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
