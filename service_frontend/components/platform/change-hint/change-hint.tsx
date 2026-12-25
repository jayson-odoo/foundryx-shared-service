'use client';

import { useEffect, useState } from 'react';
import { Sparkles, X } from 'lucide-react';
import { Alert, AlertIcon, AlertTitle, AlertToolbar } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';

const CLOSED_KEY = 'change_hints_closed';

function closedIds(): string[] {
  try {
    const ids: unknown = JSON.parse(window.localStorage.getItem(CLOSED_KEY) ?? '[]');
    return Array.isArray(ids) ? ids.filter((id): id is string => typeof id === 'string') : [];
  } catch {
    return []; // Unreadable storage: nothing is remembered as closed.
  }
}

export interface ChangeHintProps {
  /** Stable per change: once closed, it stays closed in this browser. */
  id: string;
  /** What changed, in one line of 12 words or fewer. */
  text: string;
}

/** The one-time line about a change on this screen (owner standard: every visible change has one). */
export function ChangeHint({ id, text }: ChangeHintProps) {
  // Storage is read after mount, so server and browser draw the same first page.
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(!closedIds().includes(id)), [id]);
  if (!open) return null;

  const close = () => {
    setOpen(false);
    try {
      window.localStorage.setItem(CLOSED_KEY, JSON.stringify([...closedIds(), id].slice(-50)));
    } catch {
      // Storage blocked: it stays closed for this page only.
    }
  };
  return (
    <Alert variant="info" appearance="light" size="sm" role="status" className="items-center py-1">
      <AlertIcon className="mt-0">
        <Sparkles />
      </AlertIcon>
      <AlertTitle>{text}</AlertTitle>
      <AlertToolbar>
        <Button variant="ghost" mode="icon" aria-label="Close" onClick={close}>
          <X />
        </Button>
      </AlertToolbar>
    </Alert>
  );
}
