'use client';

import { useEffect, useState } from 'react';
import { KeyRound, Lock, Plus, Trash2 } from 'lucide-react';
import type { WorkflowKeyValue } from '@/types/workflows';
import { isReadableToken, secretHost } from '@/lib/secret-headers';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { WorkflowSecrets } from './builder-adapter';
import { DynamicContentField, type DynamicContentGroup } from './dynamic-content-picker';

/** The server's own reason when it sends one (either transport's error shape). */
function reason(error: unknown): string {
  const body = (error as { body?: { error?: { message?: unknown } } } | null)?.body;
  if (typeof body?.error?.message === 'string') return body.error.message;
  return error instanceof Error ? error.message : 'The secret could not be saved.';
}

/** A secret being typed for one row. It lives here only until it is saved. */
function SecretInput({
  label,
  busy,
  onSave,
  onCancel,
}: {
  label: string;
  busy: boolean;
  onSave: (value: string) => void;
  onCancel?: () => void;
}) {
  const [value, setValue] = useState('');
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Input
        type="password"
        autoComplete="new-password"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        aria-label={label}
        placeholder="Value"
        className="min-w-0 flex-1"
      />
      <Button type="button" size="sm" disabled={busy || !value} onClick={() => onSave(value)}>
        Save value
      </Button>
      {onCancel && (
        <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
          Cancel
        </Button>
      )}
    </div>
  );
}

/**
 * The HTTP request step's headers. A secret header keeps only a reference in
 * the automation; its value is stored once, for the URL's host, and never read
 * back.
 */
export function HttpHeadersEditor({
  rows,
  url,
  secrets,
  editing,
  groups,
  currentWorkflowId,
  onChange,
  onError,
}: {
  rows: WorkflowKeyValue[];
  url: string;
  secrets: WorkflowSecrets | undefined;
  editing: boolean;
  groups: DynamicContentGroup[];
  currentWorkflowId?: string;
  onChange: (next: WorkflowKeyValue[]) => void;
  onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [replacing, setReplacing] = useState<number | null>(null);
  const [readable, setReadable] = useState<{ id: string; name: string }[]>([]);
  const host = secretHost(url);

  useEffect(() => {
    let current = true;
    secrets?.readableTokens().then(
      (list) => {
        if (current) setReadable(list);
      },
      // The list is a reminder only: a failure to read it changes nothing.
      () => undefined,
    );
    return () => {
      current = false;
    };
    // Read once per step: the adapter object is new on every host render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const update = (i: number, row: WorkflowKeyValue) =>
    onChange(rows.map((existing, index) => (index === i ? row : existing)));

  const store = async (i: number, value: string) => {
    if (!secrets) return;
    if (!host) {
      onError('Enter the URL first.');
      return;
    }
    setBusy(true);
    try {
      const row = rows[i];
      // The same reference only for the same host: another step may share it.
      const saved =
        row.secretId && row.secretHost === host
          ? await secrets.replace(row.secretId, { value, host })
          : await secrets.create({ value, host });
      update(i, { key: row.key, value: '', secretId: saved.secretId, secretHost: saved.host });
      setReplacing(null);
    } catch (error) {
      onError(reason(error));
    } finally {
      setBusy(false);
    }
  };

  const others = readable.filter((w) => w.id !== currentWorkflowId);

  return (
    <div className="flex flex-col gap-2" data-testid="key-value-editor">
      {rows.map((row, i) => {
        const moved = !!row.secretId && host !== null && row.secretHost !== host;
        const typing = editing && !!secrets && (replacing === i || moved);
        return (
          <div key={i} className="flex flex-col gap-1">
            <div className="flex items-start gap-1.5">
              <Input
                value={row.key}
                disabled={!editing}
                placeholder="header"
                aria-label={`Key ${i + 1}`}
                onChange={(e) => update(i, { ...row, key: e.target.value })}
                className="w-28 shrink-0"
              />
              <div className="min-w-0 flex-1">
                {row.secretId ? (
                  <div className="flex min-h-8.5 flex-wrap items-center gap-2 text-sm">
                    <Lock className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                    <span>Secret saved</span>
                    {editing && secrets && !typing && (
                      <Button type="button" variant="outline" size="sm" onClick={() => setReplacing(i)}>
                        Replace
                      </Button>
                    )}
                  </div>
                ) : replacing === i ? null : (
                  <DynamicContentField
                    value={row.value}
                    onChange={(value) => update(i, { ...row, value })}
                    groups={groups}
                    placeholder="Value"
                    disabled={!editing}
                    aria-label={`Value ${i + 1}`}
                  />
                )}
                {typing && (
                  <SecretInput
                    label={`Secret ${i + 1}`}
                    busy={busy}
                    onSave={(value) => void store(i, value)}
                    onCancel={moved ? undefined : () => setReplacing(null)}
                  />
                )}
              </div>
              {editing && secrets && !row.secretId && !row.value.includes('{{') && (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="size-8 shrink-0"
                  aria-label={`Make header ${i + 1} secret`}
                  title="Secret"
                  disabled={busy}
                  onClick={() => {
                    if (!host) onError('Enter the URL first.');
                    // A typed value moves into the secret store; an empty one is asked for.
                    else if (row.value) void store(i, row.value);
                    else setReplacing(i);
                  }}
                >
                  <KeyRound className="size-3.5" />
                </Button>
              )}
              {editing && (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="size-8 shrink-0 text-destructive"
                  aria-label={`Remove row ${i + 1}`}
                  onClick={() => {
                    setReplacing(null);
                    onChange(rows.filter((_, index) => index !== i));
                  }}
                >
                  <Trash2 className="size-3.5" />
                </Button>
              )}
            </div>
            {moved && (
              <p className="text-2xs text-destructive">
                Saved for {row.secretHost}. Enter it again for {host}.
              </p>
            )}
            {secrets && isReadableToken(row) && (
              <p className="text-2xs text-destructive">
                Anyone who can open this automation can read this value.
              </p>
            )}
          </div>
        );
      })}
      {editing && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="add-key-value"
          onClick={() => onChange([...rows, { key: '', value: '' }])}
        >
          <Plus className="size-3.5" /> Add row
        </Button>
      )}
      {!rows.length && !editing && <p className="text-xs text-muted-foreground">No entries.</p>}
      {others.length > 0 && (
        <div className="text-2xs text-muted-foreground" data-testid="readable-tokens">
          <p>Automations with a readable token:</p>
          <ul className="list-disc ps-4">
            {others.map((w) => (
              <li key={w.id} className="break-words">
                {w.name}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
