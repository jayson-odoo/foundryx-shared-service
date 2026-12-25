'use client';

import type { ReactNode } from 'react';
import { X } from 'lucide-react';
import { useChangeHint } from '@/hooks/use-change-hint';
import { Alert, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { COARSE_HIT_TARGET_CLASS } from '@/components/ui/primitive-classes';

/** One short line saying what is new on a changed screen, until this person closes it. */
export function ChangeHint({ id, children }: { id: string; children: ReactNode }) {
  const { open, close } = useChangeHint(id);
  if (!open) return null;
  return (
    <Alert variant="info" appearance="light" size="sm" role="status" className="my-2">
      <AlertTitle>{children}</AlertTitle>
      {/* Not the Alert's own close: that one is 16px on a touch screen (M5). */}
      <Button
        variant="inverse"
        mode="icon"
        aria-label="Dismiss"
        onClick={close}
        className={`size-4 ${COARSE_HIT_TARGET_CLASS}`}
      >
        <X className="size-4 opacity-60" />
      </Button>
    </Alert>
  );
}
