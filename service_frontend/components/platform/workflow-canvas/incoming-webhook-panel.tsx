'use client';

import { Check, Copy, RefreshCw } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { useBuilderAdapter, type IncomingWebhookSettings } from '@/components/platform/workflow-canvas/builder-adapter';
import { OneTimeSecret } from '@/components/platform/one-time-secret';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { useCopyToClipboard } from '@/hooks/use-copy-to-clipboard';
import type { WorkflowManualInput, WorkflowNodeConfig } from '@/types/workflows';

const OUTCOMES: Record<string, string> = {
  started: 'Started',
  duplicate: 'Repeat, not started again',
  contact_not_found: 'No matching customer',
  invalid_request: 'Request not understood',
};

const SAMPLE_CONTACT: Record<string, string> = {
  phone: '+60123456789',
  email: 'customer@example.com',
  contactId: 'contact-id',
};

/** Puts `value` at `a.b.0.c`, making objects and arrays on the way. */
function place(target: Record<string, unknown>, path: string, value: string) {
  const parts = path.split('.').filter(Boolean);
  let current = target as Record<string, unknown>;
  parts.forEach((part, i) => {
    if (i === parts.length - 1) {
      current[part] = value;
      return;
    }
    if (typeof current[part] !== 'object' || current[part] === null) {
      current[part] = /^\d+$/.test(parts[i + 1]) ? [] : {};
    }
    current = current[part] as Record<string, unknown>;
  });
}

/** A request the other system can send as it is, once the secret is filled in. */
export function exampleRequest(url: string, config: WorkflowNodeConfig): string {
  const body: Record<string, unknown> = {};
  const by = typeof config.contactBy === 'string' ? config.contactBy : 'phone';
  if (typeof config.contactPath === 'string') {
    place(body, config.contactPath.trim(), SAMPLE_CONTACT[by] ?? SAMPLE_CONTACT.phone);
  }
  const rows = Array.isArray(config.inputs) ? (config.inputs as WorkflowManualInput[]) : [];
  for (const row of rows) if (row.path) place(body, row.path.trim(), 'example');
  const json = JSON.stringify(body).replace(/'/g, "'\\''");
  return [
    "SECRET='whsec_...'",
    `BODY='${json}'`,
    'TS=$(date +%s)',
    `SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.*= *//')`,
    `curl -X POST '${url}' \\`,
    "  -H 'Content-Type: application/json' \\",
    '  -H "X-Fx-Timestamp: $TS" \\',
    '  -H "X-Fx-Signature: sha256=$SIG" \\',
    '  -H "X-Fx-Event-Id: $(uuidgen)" \\',
    '  --data-raw "$BODY"',
  ].join('\n');
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const { isCopied, copyToClipboard } = useCopyToClipboard();
  return (
    <Button type="button" variant="outline" size="sm" onClick={() => copyToClipboard(text)}>
      {isCopied ? <Check className="size-3.5 text-success" /> : <Copy className="size-3.5" />}
      {label}
    </Button>
  );
}

/** The address, secret, example and last request of an Incoming webhook
 * trigger. The secret is shown only in the answer that makes it. */
export function IncomingWebhookPanel({
  workflowId,
  config,
  editing,
}: {
  workflowId?: string;
  config: WorkflowNodeConfig;
  editing: boolean;
}) {
  const { incomingWebhook: host, formatDateTime, notifyError } = useBuilderAdapter();
  const [settings, setSettings] = useState<IncomingWebhookSettings | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  const load = useCallback(async () => {
    if (!host || !workflowId) return;
    try {
      setSettings(await host.get(workflowId));
    } catch {
      notifyError('The webhook address could not be loaded.');
    }
    // `notifyError` is a fresh function per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [host, workflowId]);

  useEffect(() => {
    setSecret(null);
    setSettings(null);
    load();
  }, [load]);

  if (!host) return null;
  if (!workflowId) {
    return <p className="text-xs text-muted-foreground">Save the automation to get its address.</p>;
  }
  if (!settings) return <Skeleton className="h-20 w-full" />;

  const make = async () => {
    setBusy(true);
    try {
      const made = await host.newSecret(workflowId);
      setSecret(made.secret);
      await load();
    } catch {
      notifyError('The secret could not be made.');
    } finally {
      setBusy(false);
    }
  };

  const { url, lastRequest } = settings;
  if (!url) {
    return editing ? (
      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={make}>
        Create address
      </Button>
    ) : (
      <p className="text-xs text-muted-foreground">No address yet.</p>
    );
  }
  const example = exampleRequest(url, config);
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="incoming-webhook-panel">
      <div className="flex items-center gap-1.5">
        <Input readOnly value={url} aria-label="Webhook address" className="min-w-0 font-mono text-xs" />
        <CopyButton text={url} label="Copy" />
      </div>
      {secret && <OneTimeSecret value={secret} label="Secret" />}
      {editing && (
        <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setConfirming(true)}>
          Replace secret
        </Button>
      )}
      <div className="flex min-w-0 flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-foreground">Example request</span>
          <CopyButton text={example} label="Copy example" />
        </div>
        <pre className="max-h-48 overflow-auto rounded-md border border-border bg-muted p-2 font-mono text-2xs">
          {example}
        </pre>
      </div>
      <div className="flex min-w-0 flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-foreground">Last request</span>
          <Button type="button" variant="ghost" size="sm" onClick={load}>
            <RefreshCw className="size-3.5" /> Refresh
          </Button>
        </div>
        {lastRequest ? (
          <>
            <p className="text-xs text-muted-foreground">
              {OUTCOMES[lastRequest.outcome] ?? lastRequest.outcome} · {formatDateTime(lastRequest.receivedAt)}
            </p>
            {lastRequest.body && (
              <pre className="max-h-48 overflow-auto rounded-md border border-border bg-muted p-2 font-mono text-2xs">
                {JSON.stringify(lastRequest.body, null, 2)}
              </pre>
            )}
          </>
        ) : (
          <p className="text-xs text-muted-foreground">No requests yet.</p>
        )}
      </div>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Replace the secret?</AlertDialogTitle>
            <AlertDialogDescription>
              The current secret stops working at once. The address stays the same.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={make}>Replace</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
