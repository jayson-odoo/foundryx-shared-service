'use client';

import { useRef, useState } from 'react';
import { FileText, Upload, X } from 'lucide-react';
import type { WorkflowNodeConfig } from '@/types/workflows';
import { channelCapabilities } from '@/lib/channel-capabilities';
import { Button } from '@/components/ui/button';
import { ClampedText } from '@/components/platform/clamped-text';
import type { WorkflowFiles } from './builder-adapter';
import { DynamicContentField, type DynamicContentGroup } from './dynamic-content-picker';

/** The most one step's file may weigh; the server also applies the workspace's
 * own lower limit per type. */
const MAX_BYTES = 16 * 1024 * 1024;
const ACCEPT = 'image/jpeg,image/png,video/mp4,video/3gpp,audio/*,.pdf,.docx,.xlsx,.pptx,.zip,.txt';

/** The server's own reason when it sends one (either transport's error shape). */
function reason(error: unknown): string {
  const body = (error as { body?: { error?: { message?: unknown } } } | null)?.body;
  if (typeof body?.error?.message === 'string') return body.error.message;
  return error instanceof Error ? error.message : 'The file could not be uploaded.';
}

/**
 * The File control of Send message: an uploaded file (stored in `file` as its
 * id, with its name and kind beside it for this card) or an https link, which
 * may come from an earlier step.
 */
export function SendFileField({
  files,
  value,
  fileName,
  fileKind,
  channelType,
  groups,
  disabled,
  onChange,
  onError,
}: {
  files: WorkflowFiles | undefined;
  value: string;
  fileName: string;
  fileKind: string;
  /** The named channel's type, when the step names one. */
  channelType: string | undefined;
  groups: DynamicContentGroup[];
  disabled: boolean;
  onChange: (patch: WorkflowNodeConfig) => void;
  onError: (message: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const uploaded = value.startsWith('wff_');
  const refused =
    uploaded &&
    fileKind === 'DOCUMENT' &&
    channelType !== undefined &&
    !channelCapabilities(channelType).media.document;

  const upload = async (file: File) => {
    if (!files) return;
    if (file.size > MAX_BYTES) {
      onError('The file is too large. The limit is 16 MB.');
      return;
    }
    setBusy(true);
    try {
      const stored = await files.upload(file);
      onChange({ file: stored.fileId, fileName: stored.name, fileKind: stored.kind });
    } catch (error) {
      onError(reason(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-2" data-testid="send-file-field">
      {uploaded ? (
        <div className="flex min-w-0 items-center gap-2 rounded-md border border-border px-2 py-1.5 text-sm">
          <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <ClampedText className="min-w-0 flex-1" text={fileName || value} />
          {!disabled && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              mode="icon"
              aria-label="Remove file"
              onClick={() => onChange({ file: '', fileName: '', fileKind: '' })}
            >
              <X className="size-4" />
            </Button>
          )}
        </div>
      ) : (
        <>
          {files && (
            <>
              <input
                ref={input}
                type="file"
                accept={ACCEPT}
                className="hidden"
                aria-label="Upload file"
                data-testid="send-file-input"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = '';
                  if (file) void upload(file);
                }}
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="self-start"
                disabled={disabled || busy}
                onClick={() => input.current?.click()}
              >
                <Upload className="size-4" />
                {busy ? 'Uploading' : 'Upload file'}
              </Button>
            </>
          )}
          <DynamicContentField
            value={value}
            onChange={(v) => onChange({ file: v, fileName: '', fileKind: '' })}
            groups={groups}
            placeholder="https://"
            disabled={disabled}
            aria-label="File link"
          />
        </>
      )}
      {refused && (
        <p className="text-2xs text-destructive">
          {channelCapabilities(channelType).label} does not support file attachments.
        </p>
      )}
    </div>
  );
}
