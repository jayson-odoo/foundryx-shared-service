'use client';

import { useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { toast } from '@/lib/toast';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { hubConnectorErrorMessage, useSyncInterval } from '@/hooks/use-hub-connector';

export const MIN_SYNC_MINUTES = 1;
export const MAX_SYNC_MINUTES = 1440;

/** The plain reason a typed interval is refused, or null when it is valid. */
export function intervalError(text: string): string | null {
  const value = Number(text.trim());
  if (!text.trim() || !Number.isInteger(value) || value < MIN_SYNC_MINUTES || value > MAX_SYNC_MINUTES) {
    return `Enter a number of minutes from ${MIN_SYNC_MINUTES} to ${MAX_SYNC_MINUTES}.`;
  }
  return null;
}

export interface ChangeScheduleDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}

/** Minutes between scheduled CRM stock syncs (stored per company). */
export function ChangeScheduleDialog({ open, onOpenChange, onSaved }: ChangeScheduleDialogProps) {
  const { minutes, loadFailed, retry, saving, save } = useSyncInterval(open);
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open && minutes !== null) setText(String(minutes));
    if (!open) {
      setText('');
      setError(null);
    }
  }, [open, minutes]);

  const submit = async () => {
    if (saving) return;
    const problem = intervalError(text);
    setError(problem);
    if (problem) return;
    try {
      await save(Number(text.trim()));
      toast.success('Schedule saved.');
      onSaved();
      onOpenChange(false);
    } catch (err) {
      setError(hubConnectorErrorMessage(err, 'Could not save the schedule. Please try again.'));
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Change schedule</DialogTitle>
        </DialogHeader>
        <DialogBody className="flex flex-col gap-2">
          <Label htmlFor="hub-sync-interval">Sync every (minutes) *</Label>
          <Input
            id="hub-sync-interval"
            type="number"
            inputMode="numeric"
            min={MIN_SYNC_MINUTES}
            max={MAX_SYNC_MINUTES}
            step={1}
            autoFocus
            disabled={minutes === null}
            value={text}
            aria-invalid={error ? true : undefined}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                void submit();
              }
            }}
          />
          {error && <p className="text-sm text-destructive">{error}</p>}
          {loadFailed && (
            <div className="flex items-center gap-2 text-sm text-destructive">
              <span>Could not load the schedule.</span>
              <Button variant="outline" size="sm" onClick={retry}>
                Try again
              </Button>
            </div>
          )}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void submit()} disabled={saving || minutes === null}>
            {saving && <Loader2 className="size-4 animate-spin" />}
            Save schedule
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
