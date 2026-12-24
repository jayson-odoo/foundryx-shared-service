'use client';

import { useEffect, useRef, useState } from 'react';
import { useWatch, type UseFormReturn } from 'react-hook-form';
import { ChevronDown, LoaderCircleIcon, Send } from 'lucide-react';
import { toast } from '@/lib/toast';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import {
  FormControl,
  FormField,
  FormItem,
  FormMessage,
} from '@/components/ui/form';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { CopyField } from '@/components/platform/copy-field';
import { FormRow } from '@/components/platform/resource-form';
import { ClampedText } from '@/components/platform/clamped-text';
import { Textarea } from '@/components/ui/textarea';
import { SearchSelect, type SearchSelectGroup } from '@/components/platform/search-select';
import { SecretInput } from '@/components/platform/secret-input';
import { StatusBadge } from '@/components/platform/status-badge';
import { integrationService } from '@/services/integration-service';
import { useDatetime } from '@/hooks/use-datetime';
import { useFx } from '@/hooks/use-fx';
import type { Connection, IntegrationProvider, ProviderField } from '@/types/integration';
import { CONNECTION_STATUS_REGISTRY } from './connection-status';
import { connectionTypeLabel } from './connection-types';
import { fieldHintText } from './field-hint';
import { FxSavedSecretField, fxSavedSecretWord } from './fx-saved-secret-field';
import {
  FxConnectionChip,
  FxTestResultLine,
} from '@/components/fx/pages/w4-templates/fx-connection-bits';
import { fxRunConnectionTest, targetedKey, useConnectionTestResult } from './connection-test-results';
import {
  dependentDefault,
  isFieldVisible,
  isSecretSaved,
  type ConnectionFormValues,
  storedOrEffective,
} from './connection-schema';

/** The field a refused save is about; a new object for every refusal. */
export interface RefusedField {
  name: 'provider' | 'name' | `config.${string}` | `credentials.${string}`;
}

export interface ConfigurationTabProps {
  form: UseFormReturn<ConnectionFormValues>;
  editing: boolean;
  creating: boolean;
  /** Full catalog (create: drives the provider picker). */
  providers: IntegrationProvider[];
  /** The selected/locked provider (null until picked on create). */
  provider: IntegrationProvider | null;
  onProviderChange: (provider: string) => void;
  connection: Connection | null;
  refusedField?: RefusedField | null;
}

/** Provider picker groups, sectioned by integration type. */
function providerGroups(providers: IntegrationProvider[]): SearchSelectGroup[] {
  const byType = new Map<string, IntegrationProvider[]>();
  for (const p of providers) {
    byType.set(p.type, [...(byType.get(p.type) ?? []), p]);
  }
  return Array.from(byType.entries()).map(([type, list]) => ({
    label: connectionTypeLabel(type),
    options: list.map((p: IntegrationProvider) => ({ label: p.title, value: p.provider })),
  }));
}

function fieldName(f: ProviderField): `config.${string}` | `credentials.${string}` {
  return f.secret ? `credentials.${f.key}` : `config.${f.key}`;
}

function FieldHintLine({ fieldKey, text }: { fieldKey: string; text: string }) {
  return (
    <p className="text-xs text-muted-foreground" data-field-hint={fieldKey}>
      {text}
    </p>
  );
}

/** One provider-declared field - control by type, read mode shows the value. */
function ProviderFieldRow({
  f,
  form,
  editing,
  creating,
  connection,
}: {
  f: ProviderField;
  form: UseFormReturn<ConnectionFormValues>;
  editing: boolean;
  creating: boolean;
  connection: Connection | null;
}) {
  const fx = useFx();
  // SS-STOCK-PAGE-PAUSE-CONFIG - a provider's read-only hint under the field
  // (e.g. AutoCount's pages/run-time estimate), live while editing.
  const liveValue = useWatch({ control: form.control, name: fieldName(f) });
  const liveConfig = useWatch({ control: form.control, name: 'config' });
  const hint = connection?.fieldHints?.[f.key];
  const saved = !creating && isSecretSaved(f, connection?.savedSecrets);
  if (!editing) {
    // Same resolution as the edit prefill (`storedOrEffective`): a legacy
    // Sorento connection reads "1 (legacy)" here too, never "-".
    const value = f.secret ? undefined : storedOrEffective(f, connection?.config ?? {});
    // The stored value, not the decorated display value.
    const stored = connection?.config ?? {};
    const hintText = f.secret ? null : fieldHintText(hint, stored[f.key], stored);
    return (
      <FormRow label={f.label}>
        {f.secret && !saved ? (
          '-'
        ) : f.secret ? (
          fx ? (
            // Write-only (gap audit 11): never a value, never a mask that
            // looks like one. The API returns no ending to show.
            <span className="text-(--fx-ink-2)" data-fx-saved-secret={f.key}>
              {fxSavedSecretWord(f)}
            </span>
          ) : (
            <span className="text-muted-foreground">••••••••</span>
          )
        ) : f.type === 'select' ? (
          (f.options?.find((o) => o.value === value)?.label ?? (value || '-'))
        ) : f.type === 'textarea' && value ? (
          <span className="whitespace-pre-line [overflow-wrap:anywhere]">{value}</span>
        ) : (
          value || '-'
        )}
        {hintText && <FieldHintLine fieldKey={f.key} text={hintText} />}
      </FormRow>
    );
  }
  const editHintText = f.secret ? null : fieldHintText(hint, liveValue, liveConfig ?? {});

  return (
    <FormRow label={f.label} required={f.required && (!f.secret || !saved)}>
      <FormField
        control={form.control}
        name={fieldName(f)}
        render={({ field }) => (
          <FormItem className="max-w-sm">
            <FormControl>
              {f.secret && fx && saved ? (
                <FxSavedSecretField
                  field={f}
                  value={field.value ?? ''}
                  onChange={field.onChange}
                  onBlur={field.onBlur}
                  name={field.name}
                  inputRef={field.ref}
                />
              ) : f.secret ? (
                <SecretInput
                  placeholder={!saved ? f.placeholder : '•••••••• (leave blank to keep)'}
                  {...field}
                  value={field.value ?? ''}
                />
              ) : f.type === 'select' ? (
                <Select value={field.value ?? ''} onValueChange={field.onChange}>
                  <SelectTrigger>
                    <SelectValue placeholder={f.placeholder} />
                  </SelectTrigger>
                  <SelectContent>
                    {(f.options ?? []).map((o) => (
                      <SelectItem key={o.value} value={o.value}>
                        {o.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : f.type === 'textarea' ? (
                <Textarea rows={6} placeholder={f.placeholder} {...field} value={field.value ?? ''} />
              ) : (
                <Input
                  type={f.type === 'number' ? 'number' : 'text'}
                  placeholder={f.placeholder}
                  {...field}
                  value={field.value ?? ''}
                />
              )}
            </FormControl>
            {editHintText && <FieldHintLine fieldKey={f.key} text={editHintText} />}
            <FormMessage />
          </FormItem>
        )}
      />
    </FormRow>
  );
}

export function ConfigurationTab({
  form,
  editing,
  creating,
  providers,
  provider,
  onProviderChange,
  connection,
  refusedField = null,
}: ConfigurationTabProps) {
  const [showAdvanced, setShowAdvanced] = useState(false);
  const cardRef = useRef<HTMLDivElement>(null);
  const takenTo = useRef<RefusedField | null>(null);

  // A refused save takes the person to the field, inside Advanced too.
  useEffect(() => {
    if (!refusedField || takenTo.current === refusedField) return;
    const { name } = refusedField;
    if (!showAdvanced && provider?.fields.some((f) => f.advanced && fieldName(f) === name)) {
      setShowAdvanced(true);
      return;
    }
    takenTo.current = refusedField;
    cardRef.current
      ?.querySelector<HTMLElement>('[data-invalid="true"] :is(input, textarea, button)')
      ?.focus();
  }, [refusedField, showAdvanced, provider]);

  // Registry-driven dependent defaults (`ProviderField.defaultsFrom`): when a
  // driver select changes, reset its dependants that still hold a stock
  // default (the SQL provider's port follows its dialect, AC-22-04). Generic -
  // no provider-specific branch here.
  useEffect(() => {
    const dependants = (provider?.fields ?? []).filter((f) => f.defaultsFrom && !f.secret);
    if (dependants.length === 0) return;
    const subscription = form.watch((values, { name }) => {
      if (!name?.startsWith('config.')) return;
      const driverKey = name.slice('config.'.length);
      for (const f of dependants) {
        if (f.defaultsFrom?.field !== driverKey) continue;
        const next = dependentDefault(
          f,
          values.config?.[driverKey] ?? '',
          values.config?.[f.key] ?? '',
        );
        if (next !== null) form.setValue(`config.${f.key}`, next, { shouldDirty: true });
      }
    });
    return () => subscription.unsubscribe();
  }, [form, provider]);

  // Live values while editing, the stored record while read-only (plan
  // sprint-5/08, D11) - a `showWhen` field is hidden/shown reactively as its
  // driver select changes, and never rendered at all for a saved connection
  // whose driver currently hides it.
  const liveConfig = useWatch({ control: form.control, name: 'config' });
  const visibilityConfig = editing ? (liveConfig ?? {}) : (connection?.config ?? {});
  const shown = (f: ProviderField) => isFieldVisible(f, visibilityConfig);

  const basic = (provider?.fields.filter((f) => !f.advanced) ?? []).filter(shown);
  const advanced = (provider?.fields.filter((f) => f.advanced) ?? []).filter(shown);
  // Read mode: surface advanced fields that actually hold a value.
  const advancedVisible = editing
    ? showAdvanced
    : advanced.some((f) => !f.secret && (connection?.config[f.key] ?? '') !== '');

  return (
    <Card ref={cardRef}>
      <CardContent className="py-1">
        <FormRow label="Provider" required={creating}>
          {creating ? (
            <FormField
              control={form.control}
              name="provider"
              render={({ field }) => (
                <FormItem className="max-w-sm">
                  <FormControl>
                    <SearchSelect
                      groups={providerGroups(providers)}
                      value={field.value || null}
                      onChange={onProviderChange}
                      placeholder="Pick a provider…"
                      ariaLabel="Provider"
                    />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />
          ) : (
            <div className="flex flex-col">
              <span>{provider?.title ?? connection?.provider}</span>
              <span className="text-xs text-muted-foreground">
                {connection && connectionTypeLabel(connection.type)}
              </span>
            </div>
          )}
        </FormRow>

        {provider && (
          <FormRow label="Name" required={editing}>
            {editing ? (
              <FormField
                control={form.control}
                name="name"
                render={({ field }) => (
                  <FormItem className="max-w-sm">
                    <FormControl>
                      <Input placeholder="e.g. Company mail server" {...field} />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
            ) : (
              (connection?.name ?? '-')
            )}
          </FormRow>
        )}

        {provider && (
          <>
            {(provider.copyValues ?? []).map((c) => (
              <FormRow key={c.label} label={c.label}>
                <div className="max-w-sm">
                  <CopyField value={c.value} ariaLabel={c.label} wrap />
                </div>
              </FormRow>
            ))}
            {basic.map((f) => (
              <ProviderFieldRow
                key={f.key}
                f={f}
                form={form}
                editing={editing}
                creating={creating}
                connection={connection}
              />
            ))}

            {advanced.length > 0 && editing && (
              <div className="py-2.5">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setShowAdvanced((s) => !s)}
                >
                  <ChevronDown
                    className={showAdvanced ? 'rotate-180 transition-transform' : 'transition-transform'}
                  />
                  Advanced
                </Button>
              </div>
            )}
            {advancedVisible &&
              advanced.map((f) => (
                <ProviderFieldRow
                  key={f.key}
                  f={f}
                  form={form}
                  editing={editing}
                  creating={creating}
                  connection={connection}
                />
              ))}
          </>
        )}
      </CardContent>
    </Card>
  );
}

export interface HealthCardProps {
  connection: Connection;
  provider: IntegrationProvider | null;
  canManage: boolean;
  /** Refresh the record after a test settles status/lastTestedAt. */
  onChanged: (c: Connection | null) => void;
}

/**
 * Connection health + the provider's OPTIONAL targeted test (SMTP: send a
 * real email - needs an input, so it lives here rather than in the action
 * registry). The plain connection check is the registry's Test action.
 */
export function HealthCard(props: HealthCardProps) {
  // Foundryx UIUX switch: the status chip and test results beside the
  // tests while on; today's card while off.
  return useFx() ? <FxHealthCard {...props} /> : <HealthCardLegacy {...props} />;
}

/**
 * Foundryx UIUX switch only: the same card and the same requests; the status
 * is the playbook chip, and each test's result sits under the test that ran
 * it (the record's Test connection under the status, the targeted test under
 * its button) instead of a toast.
 */
function FxHealthCard({ connection, provider, canManage, onChanged }: HealthCardProps) {
  const [target, setTarget] = useState('');
  const { formatDateTime } = useDatetime();
  const plain = useConnectionTestResult(connection.id);
  const targeted = useConnectionTestResult(targetedKey(connection.id));
  const busy = targeted === 'testing';

  const runTargeted = async () => {
    if (!target.trim()) return;
    await fxRunConnectionTest(connection.id, target.trim());
    try {
      onChanged(await integrationService.get(connection.id));
    } catch {
      // The result line already says what happened.
    }
  };

  return (
    <Card className="mt-5">
      <CardContent className="py-1">
        <FormRow label="Status">
          <div className="flex flex-col gap-1">
            <FxConnectionChip status={connection.status} className="w-fit" />
            {/* Its reason already sits in Last error below; never twice. */}
            {!(plain && plain !== 'testing' && !plain.ok && plain.message === connection.lastError) && (
              <FxTestResultLine result={plain} />
            )}
          </div>
        </FormRow>
        <FormRow label="Last tested">
          {connection.lastTestedAt ? formatDateTime(connection.lastTestedAt) : 'Never'}
        </FormRow>
        {connection.lastError && (
          <FormRow label="Last error">
            <span className="text-(--fx-warn-ink) [overflow-wrap:anywhere]">{connection.lastError}</span>
          </FormRow>
        )}
        {canManage && provider?.testTarget && (
          <FormRow label={provider.testTarget.label}>
            <div className="flex max-w-sm flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <Input
                  value={target}
                  placeholder={provider.testTarget.placeholder}
                  aria-label={provider.testTarget.label}
                  onChange={(e) => setTarget(e.target.value)}
                  disabled={busy}
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => void runTargeted()}
                  disabled={busy || !target.trim()}
                >
                  {busy ? <LoaderCircleIcon className="size-3.5 animate-spin" /> : <Send className="size-3.5" />}
                  {provider.testLabel}
                </Button>
              </div>
              {targeted !== 'testing' && <FxTestResultLine result={targeted} />}
            </div>
          </FormRow>
        )}
      </CardContent>
    </Card>
  );
}

function HealthCardLegacy({ connection, provider, canManage, onChanged }: HealthCardProps) {
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  // Session-tz formatter (plan sprint-2/05) - never the tz-blind lib/format.
  const { formatDateTime } = useDatetime();

  const runTargeted = async () => {
    if (!target.trim()) return;
    setBusy(true);
    try {
      const result = await integrationService.test(connection.id, target.trim());
      if (result.ok) toast.success(result.message);
      else toast.error(result.message);
      onChanged(await integrationService.get(connection.id));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Test failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="mt-5">
      <CardContent className="py-1">
        <FormRow label="Status">
          <StatusBadge status={connection.status} registry={CONNECTION_STATUS_REGISTRY} />
        </FormRow>
        <FormRow label="Last tested">
          {connection.lastTestedAt ? formatDateTime(connection.lastTestedAt) : 'Never'}
        </FormRow>
        {connection.lastError && (
          <FormRow label="Last error">
            <ClampedText text={connection.lastError} lines={2} className="text-destructive" />
          </FormRow>
        )}
        {canManage && provider?.testTarget && (
          <FormRow label={provider.testTarget.label}>
            <div className="flex max-w-sm items-center gap-2">
              <Input
                value={target}
                placeholder={provider.testTarget.placeholder}
                onChange={(e) => setTarget(e.target.value)}
                disabled={busy}
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void runTargeted()}
                disabled={busy || !target.trim()}
              >
                {busy ? <LoaderCircleIcon className="size-3.5 animate-spin" /> : <Send className="size-3.5" />}
                {provider.testLabel}
              </Button>
            </div>
          </FormRow>
        )}
      </CardContent>
    </Card>
  );
}
