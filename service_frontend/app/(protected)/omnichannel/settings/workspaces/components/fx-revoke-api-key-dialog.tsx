'use client';

/**
 * The revoke choice for a key that made webhooks or automations, with the
 * Foundryx UIUX switch on (slice W2-WS). Same question and the same answer
 * as with the switch off (`onConfirm(choice)`, which parks the
 * deferred revoke): the confirm words and buttons follow the playbook
 * ("Revoke Order sync?", "Keep key" focused, red "Revoke key" with the press
 * and hold from the settings). `FxConfirmDialog` has no slot for the
 * list of items and its ticks, so its look is repeated here.
 */
import { useEffect, useRef, useState } from 'react';
import { useFxSetting } from '@/hooks/use-fx';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog';
import { FxHoldButton } from '@/components/fx/actions/confirm-dialog';
import { useHideMainAction } from '@/components/fx/actions/page-actions-context';
import type { KeyMadeItems } from '@/types/api-keys';
import { DEFAULT_REVOKE_CHOICE, KeyMadeItemsChoice, madeItemsLine } from './key-made-items';
import type { RevokeApiKeyDialogProps } from './revoke-api-key-dialog';

/** "3 items made with this key. It stops working at once." */
export function fxRevokeLine(items: KeyMadeItems): string {
  return `${madeItemsLine(items)}. It stops working at once.`;
}

export function FxRevokeApiKeyDialog({
  keyId,
  keyName,
  items,
  onConfirm,
  onCancel,
}: RevokeApiKeyDialogProps) {
  const open = keyId !== null;
  const [choice, setChoice] = useState(DEFAULT_REVOKE_CHOICE);
  const [said, setSaid] = useState('');
  const keepRef = useRef<HTMLButtonElement>(null);
  const holdOn = useFxSetting('hold') !== false;
  const holdMs = Number(useFxSetting('hold-time') ?? 3) * 1000;
  useHideMainAction(open);

  useEffect(() => {
    if (keyId !== null) {
      setChoice(DEFAULT_REVOKE_CHOICE);
      setSaid('');
    }
  }, [keyId]);

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onCancel()}>
      <DialogContent
        role="alertdialog"
        showCloseButton={false}
        data-fx-confirm=""
        className="max-w-md gap-3 rounded-(--fx-r-l) border-(--fx-line) bg-(--fx-surface) p-6 text-(--fx-ink) max-sm:w-[calc(100%-32px)]"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          keepRef.current?.focus({ preventScroll: true });
        }}
      >
        <DialogTitle className="line-clamp-2 shrink-0 break-all text-lg font-bold text-(--fx-ink)">
          {`Revoke ${keyName ?? ''}?`}
        </DialogTitle>
        <DialogDescription className="text-sm text-(--fx-ink-2)">
          {items && fxRevokeLine(items)}
        </DialogDescription>
        {items && (
          <KeyMadeItemsChoice
            items={items}
            choice={choice}
            onChange={setChoice}
            labelClassName="text-(--fx-ink)"
          />
        )}
        <div className="mt-2 flex flex-nowrap items-start justify-end gap-2">
          <Button
            ref={keepRef}
            type="button"
            variant="fx-quiet"
            className="h-auto min-h-11 rounded-(--fx-r-pill) px-5"
            onClick={onCancel}
          >
            Keep key
          </Button>
          {holdOn ? (
            <FxHoldButton
              label="Revoke key"
              holdMs={holdMs}
              destructive
              onHoldStart={() => setSaid('Hold to confirm')}
              onConfirm={() => onConfirm(choice)}
            />
          ) : (
            <Button
              type="button"
              variant="fx-main"
              className="h-auto min-h-11 rounded-(--fx-r-pill) px-5"
              onClick={() => onConfirm(choice)}
            >
              Revoke key
            </Button>
          )}
        </div>
        <span role="status" aria-live="polite" className="sr-only">
          {said}
        </span>
      </DialogContent>
    </Dialog>
  );
}
