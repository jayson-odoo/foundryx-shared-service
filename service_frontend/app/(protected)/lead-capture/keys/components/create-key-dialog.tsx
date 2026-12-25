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
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { OneTimeSecret } from '@/components/platform/one-time-secret';
import { useCreateLeadKey } from '@/hooks/use-create-lead-key';
import { leadCaptureErrorMessage } from '@foundryx/lead-capture/lib/errors';
import type { LeadKeyScope } from '@foundryx/lead-capture/types/lead-capture';

export interface CreateKeyDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: () => void;
}

/** Name the key, then show the full key ONCE. Closing clears it. */
export function CreateKeyDialog({ open, onOpenChange, onCreated }: CreateKeyDialogProps) {
  const { creating, create } = useCreateLeadKey();
  const [name, setName] = useState('');
  const [scope, setScope] = useState<LeadKeyScope>('manage');
  const [fullKey, setFullKey] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      setName('');
      setScope('manage');
      setFullKey(null);
    }
  }, [open]);

  const submit = async () => {
    const trimmed = name.trim();
    if (!trimmed || creating) return;
    try {
      const created = await create(trimmed, scope);
      setFullKey(created.key);
      onCreated();
    } catch (err) {
      toast.error(leadCaptureErrorMessage(err, 'Could not create the key. Please try again.'));
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{fullKey ? 'Key created' : 'Create key'}</DialogTitle>
        </DialogHeader>
        {fullKey ? (
          <>
            <DialogBody>
              <OneTimeSecret value={fullKey} label="Key" />
            </DialogBody>
            <DialogFooter>
              <Button variant="primary" onClick={() => onOpenChange(false)}>
                Done
              </Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <DialogBody className="flex flex-col gap-2">
              <Label htmlFor="lead-key-name">Name *</Label>
              <Input
                id="lead-key-name"
                autoFocus
                maxLength={200}
                value={name}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void submit();
                  }
                }}
              />
              <Label id="lead-key-scope" className="mt-2">
                Access
              </Label>
              <ToggleGroup
                type="single"
                value={scope}
                onValueChange={(v) => {
                  if (v === 'manage' || v === 'leads') setScope(v);
                }}
                aria-labelledby="lead-key-scope"
                className="justify-start"
              >
                <ToggleGroupItem value="manage">Full access</ToggleGroupItem>
                <ToggleGroupItem value="leads">No keys or settings</ToggleGroupItem>
              </ToggleGroup>
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" onClick={() => onOpenChange(false)} disabled={creating}>
                Cancel
              </Button>
              <Button variant="primary" onClick={submit} disabled={creating || !name.trim()}>
                {creating && <Loader2 className="size-4 animate-spin" />}
                Create
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
