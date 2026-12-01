'use client';

/** Create a partner key, then show the full key ONCE. Closing drops it. */
import { useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import type {
  ClientApp,
  CreatePartnerKeyInput,
  MintPartnerKeyResult,
} from '@/types/omnichannel';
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
import { OneTimeSecret } from '@/components/platform/one-time-secret';
import { SearchSelect } from '@/components/platform/search-select';
import { OriginsEditor } from '../../embed/origins-editor';

const NO_ORIGINS: string[] = [];

export interface CreatePartnerKeyDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  apps: ClientApp[];
  /** The client app whose section opened the dialog. */
  defaultClientAppId: string | null;
  onMint: (input: CreatePartnerKeyInput) => Promise<MintPartnerKeyResult>;
}

export function CreatePartnerKeyDialog({
  open,
  onOpenChange,
  apps,
  defaultClientAppId,
  onMint,
}: CreatePartnerKeyDialogProps) {
  const [name, setName] = useState('');
  const [clientAppId, setClientAppId] = useState<string | null>(null);
  const [origins, setOrigins] = useState<string[]>([]);
  const [originDraft, setOriginDraft] = useState('');
  const [fullKey, setFullKey] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // Clear everything on close - the plaintext never outlives the dialog.
  useEffect(() => {
    if (open) {
      setClientAppId(defaultClientAppId);
      return;
    }
    setName('');
    setOrigins([]);
    setOriginDraft('');
    setFullKey(null);
  }, [open, defaultClientAppId]);

  // A typed origin that was never added would be silently left off the key.
  const ready =
    !!name.trim() && !!clientAppId && !originDraft.trim() && !submitting;

  const submit = async () => {
    if (!ready || !clientAppId) return;
    setSubmitting(true);
    try {
      const result = await onMint({
        name: name.trim(),
        clientAppId,
        allowedReturnOrigins: origins,
      });
      setFullKey(result.fullKey);
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : 'Could not create the partner key.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    // Not closable mid-request: the key in the answer could never be shown.
    <Dialog open={open} onOpenChange={(v) => !submitting && onOpenChange(v)}>
      <DialogContent
        className="max-h-[90vh] max-w-lg overflow-y-auto"
        aria-describedby={undefined}
      >
        <DialogHeader>
          <DialogTitle>
            {fullKey ? 'Partner key created' : 'Create partner key'}
          </DialogTitle>
        </DialogHeader>
        {fullKey ? (
          <>
            <DialogBody className="flex flex-col gap-2">
              <p className="text-sm font-semibold">
                This is the key, not the key id
              </p>
              <OneTimeSecret value={fullKey} label="Partner key" />
            </DialogBody>
            <DialogFooter>
              <Button variant="primary" onClick={() => onOpenChange(false)}>
                Done
              </Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <DialogBody className="flex flex-col gap-4">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="partner-key-name">Name</Label>
                <Input
                  id="partner-key-name"
                  autoFocus
                  maxLength={120}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label>Client app</Label>
                <SearchSelect
                  options={apps.map((a) => ({ label: a.name, value: a.id }))}
                  value={clientAppId}
                  onChange={setClientAppId}
                  placeholder="Choose a client app"
                  ariaLabel="Client app"
                />
              </div>
              <div className="flex min-w-0 flex-col gap-1.5">
                <Label>Allowed return origins</Label>
                <OriginsEditor
                  bare
                  origins={NO_ORIGINS}
                  onChange={setOrigins}
                  onDraftChange={setOriginDraft}
                />
              </div>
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
                Create key
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
