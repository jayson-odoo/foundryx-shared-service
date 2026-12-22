'use client';

/** Replace one partner key's allowed return origins. */
import { useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import type { PartnerKey } from '@/types/omnichannel';
import { toast } from '@/lib/toast';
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
import { OriginsEditor } from '../../embed/origins-editor';

export interface EditPartnerKeyOriginsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  partnerKey: PartnerKey | null;
  onSave: (id: string, origins: string[]) => Promise<void>;
}

export function EditPartnerKeyOriginsDialog({
  open,
  onOpenChange,
  partnerKey,
  onSave,
}: EditPartnerKeyOriginsDialogProps) {
  /** null until the list is touched. */
  const [edited, setEdited] = useState<string[] | null>(null);
  const [originDraft, setOriginDraft] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (open) return;
    setEdited(null);
    setOriginDraft('');
  }, [open]);

  const current = partnerKey?.allowedReturnOrigins ?? [];
  const dirty =
    edited !== null && JSON.stringify(edited) !== JSON.stringify(current);
  const ready = dirty && !originDraft.trim() && !submitting;

  const submit = async () => {
    if (!ready || !partnerKey || !edited) return;
    setSubmitting(true);
    try {
      await onSave(partnerKey.id, edited);
      toast.success('Allowed return origins saved.');
      onOpenChange(false);
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : 'Could not save the allowed return origins.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(v) => !submitting && onOpenChange(v)}>
      <DialogContent className="max-h-[90vh] max-w-lg overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Allowed return origins</DialogTitle>
          <DialogDescription className="break-words">
            {partnerKey?.name}
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="min-w-0">
          {partnerKey && (
            <OriginsEditor
              bare
              origins={partnerKey.allowedReturnOrigins}
              onChange={setEdited}
              onDraftChange={setOriginDraft}
            />
          )}
        </DialogBody>
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={submitting}
          >
            Cancel
          </Button>
          <Button variant="primary" onClick={submit} disabled={!ready}>
            {submitting && <Loader2 className="size-4 animate-spin" />}
            Save changes
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
