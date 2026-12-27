'use client';

import { useEffect, useState } from 'react';
import { Braces } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { SearchSelect } from '@/components/platform/search-select/search-select';
import type { HostContactField, HostContactFields } from './builder-adapter';
import { DynamicContentField, type DynamicContentGroup } from './dynamic-content-picker';

/** What a field's value looks like: the host's `type`, or the workspace's. */
export interface ContactFieldShape {
  type?: string;
  options?: { value: string; label: string }[];
}

const YES_NO = [
  { value: 'true', label: 'Yes' },
  { value: 'false', label: 'No' },
];

function choicesOf(field: ContactFieldShape | undefined): { value: string; label: string }[] | null {
  if (field?.type === 'boolean' || field?.type === 'checkbox') return YES_NO;
  return field?.type === 'list' && field.options?.length ? field.options : null;
}

/**
 * Update contact field's value: a list or yes/no is picked, a number or date
 * is typed into its own input, and any of them can instead take a value from
 * an earlier step. The stored value stays text.
 */
export function ContactFieldValue({
  field,
  value,
  editing,
  groups,
  label,
  onChange,
}: {
  field: ContactFieldShape | undefined;
  value: string;
  editing: boolean;
  groups: DynamicContentGroup[];
  label: string;
  onChange: (value: string) => void;
}) {
  const [fromStep, setFromStep] = useState(false);
  const choices = choicesOf(field);
  const inputType = field?.type === 'number' || field?.type === 'date' ? field.type : null;
  const merged = value.includes('{{');
  const picking = (choices !== null || inputType !== null) && !fromStep && !merged;

  if (choices === null && inputType === null) {
    return (
      <DynamicContentField
        value={value}
        onChange={onChange}
        groups={groups}
        disabled={!editing}
        aria-label={label}
      />
    );
  }

  const stale = picking && choices !== null && value !== '' && !choices.some((c) => c.value === value);
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-start gap-1.5">
        <div className="min-w-0 flex-1">
          {!picking ? (
            <DynamicContentField
              value={value}
              onChange={onChange}
              groups={groups}
              disabled={!editing}
              aria-label={label}
            />
          ) : choices !== null ? (
            <SearchSelect
              options={choices}
              value={stale ? null : value || null}
              onChange={onChange}
              ariaLabel={label}
              placeholder={stale ? value : 'Choose a value…'}
              searchPlaceholder="Search…"
              disabled={!editing}
            />
          ) : (
            <Input
              type={inputType ?? 'text'}
              value={value}
              onChange={(e) => onChange(e.target.value)}
              disabled={!editing}
              aria-label={label}
            />
          )}
        </div>
        {editing && (
          <Button
            type="button"
            variant={picking ? 'ghost' : 'secondary'}
            size="icon"
            className="size-8 shrink-0"
            aria-label="Value from an earlier step"
            aria-pressed={!picking}
            title="Value from an earlier step"
            onClick={() => {
              setFromStep(picking);
              onChange('');
            }}
          >
            <Braces className="size-3.5" />
          </Button>
        )}
      </div>
      {stale && (
        <p className="text-2xs text-destructive">This value is not one of the field&apos;s choices.</p>
      )}
    </div>
  );
}

/** The same control for one of the host's own fields, read from the host. */
export function HostContactFieldValue({
  host,
  fieldKey,
  ...props
}: Omit<Parameters<typeof ContactFieldValue>[0], 'field'> & {
  host: HostContactFields;
  fieldKey: string;
}) {
  const [fields, setFields] = useState<HostContactField[]>([]);
  useEffect(() => {
    let current = true;
    host.list().then(
      (list) => {
        if (current) setFields(list);
      },
      // The field picker above reports the failure; the value stays text.
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [host, fieldKey]);
  return <ContactFieldValue {...props} field={fields.find((f) => f.key === fieldKey)} />;
}
