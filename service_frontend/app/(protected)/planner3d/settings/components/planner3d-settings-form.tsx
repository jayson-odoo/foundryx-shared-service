'use client';

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { TriangleAlert } from 'lucide-react';
import {
  PLANNER3D_ENGINE_LABELS,
  type Planner3dEngine,
  type Planner3dSettings,
  type Planner3dSettingsUpdate,
} from '@/types/planner3d';
import { ApiError } from '@/lib/api-client';
import { toast } from '@/lib/toast';
import {
  planner3dErrorMessage,
  usePlanner3dSettings,
} from '@/hooks/use-planner3d';
import { Alert, AlertIcon, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { COARSE_HIT_TARGET_CLASS } from '@/components/ui/primitive-classes';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { ChangeHint } from '@/components/platform/change-hint';
import { FormRow } from '@/components/platform/resource-form';
import { SearchSelect } from '@/components/platform/search-select';

/** A money input's text, or the error shown next to it on Save (never while typing). */
export function capError(text: string): string | null {
  const t = text.trim();
  if (!t) return 'Enter an amount.';
  const n = Number(t);
  if (!Number.isFinite(n) || n <= 0) return 'Enter an amount above 0.';
  if (n > 10000) return 'Enter an amount up to 10,000.';
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return 'Use at most 2 decimal places.';
  return null;
}

export function formatUsd(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? `US$ ${value.toFixed(2)}`
    : '-';
}

const ENGINE_OPTIONS = (
  Object.keys(PLANNER3D_ENGINE_LABELS) as Planner3dEngine[]
).map((value) => ({
  value,
  label: PLANNER3D_ENGINE_LABELS[value],
}));

interface Draft {
  modelEngine: Planner3dEngine;
  anthropicConnectionId: string | null;
  jobCap: string;
  monthlyCap: string;
  rendersPerDesign: string;
  dailyRenders: string;
  studioDailyStarts: string;
  studioHourlyStarts: string;
  plannerCode: string;
}

function draftOf(s: Planner3dSettings): Draft {
  return {
    modelEngine: s.modelEngine,
    anthropicConnectionId: s.anthropicConnectionId,
    jobCap: s.jobCapUsd.toFixed(2),
    monthlyCap: s.monthlyCapUsd.toFixed(2),
    rendersPerDesign: String(s.publicRendersPerDesign),
    dailyRenders: String(s.publicDailyRenders),
    studioDailyStarts: String(s.studioDailyStarts),
    studioHourlyStarts: String(s.studioHourlyStarts),
    plannerCode: s.plannerCode ?? '',
  };
}

/** A whole number from `min` to `max`, checked on Save only (typing is never fought). */
function countError(raw: string, max: number, min = 0): string | null {
  const text = raw.trim();
  if (!/^\d+$/.test(text) || Number(text) > max || Number(text) < min)
    return `Enter a whole number from ${min} to ${max.toLocaleString('en')}.`;
  return null;
}

export function Planner3dSettingsForm() {
  const { settings, loading, error, reload, saving, save } =
    usePlanner3dSettings();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [errors, setErrors] = useState<{
    jobCap?: string;
    monthlyCap?: string;
    connection?: string;
    rendersPerDesign?: string;
    dailyRenders?: string;
    studioDailyStarts?: string;
    studioHourlyStarts?: string;
    plannerCode?: string;
  }>({});

  // Start the draft once; a later save (the planner switch saves on its own) must not wipe typed values.
  useEffect(() => {
    if (settings) setDraft((current) => current ?? draftOf(settings));
  }, [settings]);

  const connectionOptions = useMemo(
    () =>
      (settings?.connections ?? []).map((c) => ({
        value: c.id,
        label: c.name,
      })),
    [settings],
  );

  if (error) {
    return (
      <Card>
        <CardContent className="flex flex-col items-start gap-3 py-6">
          <p className="text-sm">{error}</p>
          <Button variant="outline" onClick={reload}>
            Try again
          </Button>
        </CardContent>
      </Card>
    );
  }
  if (loading || !settings || !draft) {
    return (
      <Card>
        <CardContent className="flex flex-col gap-3 py-6" aria-busy="true">
          <Skeleton className="h-8 w-full sm:max-w-md" />
          <Skeleton className="h-8 w-full sm:max-w-md" />
          <Skeleton className="h-8 w-full sm:max-w-md" />
        </CardContent>
      </Card>
    );
  }

  const claude = draft.modelEngine === 'claude';
  const noConnection = claude && connectionOptions.length === 0;
  const saved = draftOf(settings);
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved);
  const codeDirty = draft.plannerCode.trim() !== saved.plannerCode;
  // Only the link code changed: it saves with the SAVED values of the rest (like the
  // switch), so a tenant with no Anthropic connection can still set its planner link.
  const codeOnly =
    codeDirty &&
    JSON.stringify({ ...draft, plannerCode: '' }) ===
      JSON.stringify({ ...saved, plannerCode: '' });

  // The public page switch saves on its own, at once, with the SAVED values of the rest:
  // it must work for a tenant with no Anthropic connection, and never carry an unsaved draft.
  const onPublicPlanner = async (on: boolean) => {
    try {
      await save({
        modelEngine: settings.modelEngine,
        anthropicConnectionId: settings.anthropicConnectionId,
        jobCapUsd: settings.jobCapUsd,
        monthlyCapUsd: settings.monthlyCapUsd,
        publicPlannerEnabled: on,
      });
      toast.success(
        on
          ? 'Public bathroom planner is on.'
          : 'Public bathroom planner is off.',
      );
    } catch (err) {
      toast.error(planner3dErrorMessage(err, 'Could not save the settings.'));
    }
  };

  // Same as the planner switch: saves on its own with the SAVED values of the rest.
  const onSampleRenders = async (on: boolean) => {
    try {
      await save({
        modelEngine: settings.modelEngine,
        anthropicConnectionId: settings.anthropicConnectionId,
        jobCapUsd: settings.jobCapUsd,
        monthlyCapUsd: settings.monthlyCapUsd,
        publicPlannerEnabled: settings.publicPlannerEnabled,
        stubRendersOnPublicPage: on,
      });
      toast.success(on ? 'Sample renders are on.' : 'Sample renders are off.');
    } catch (err) {
      toast.error(planner3dErrorMessage(err, 'Could not save the settings.'));
    }
  };

  // The designer studio's settings: each saves on its own, like the planner switch.
  const saveStudio = async (
    change: Partial<Planner3dSettingsUpdate>,
    message: string,
  ) => {
    try {
      await save({
        modelEngine: settings.modelEngine,
        anthropicConnectionId: settings.anthropicConnectionId,
        jobCapUsd: settings.jobCapUsd,
        monthlyCapUsd: settings.monthlyCapUsd,
        publicPlannerEnabled: settings.publicPlannerEnabled,
        ...change,
      });
      toast.success(message);
    } catch (err) {
      toast.error(planner3dErrorMessage(err, 'Could not save the settings.'));
    }
  };
  const onStudioSwitch = (
    field:
      | 'studioStaffEnabled'
      | 'studioPublicEnabled'
      | 'studioPicturesEnabled',
    label: string,
    on: boolean,
  ) => saveStudio({ [field]: on }, `${label} is ${on ? 'on' : 'off'}.`);

  // A field's error goes when the field changes, so the saved value typed back is clean again (F958).
  const edit = (change: Partial<Draft>, field?: keyof typeof errors) => {
    setDraft({ ...draft, ...change });
    if (field && errors[field]) setErrors({ ...errors, [field]: undefined });
  };

  // A taken or invalid link code shows next to its field; anything else is a toast.
  const onSaveError = (err: unknown) => {
    if (err instanceof ApiError && err.code === 'code') {
      setErrors((current) => ({
        ...current,
        plannerCode: planner3dErrorMessage(err, 'Check the link code.'),
      }));
      return;
    }
    toast.error(planner3dErrorMessage(err, 'Could not save the settings.'));
  };

  const onSave = async () => {
    if (codeOnly) {
      setErrors({});
      try {
        const next = await save({
          modelEngine: settings.modelEngine,
          anthropicConnectionId: settings.anthropicConnectionId,
          jobCapUsd: settings.jobCapUsd,
          monthlyCapUsd: settings.monthlyCapUsd,
          publicPlannerEnabled: settings.publicPlannerEnabled,
          plannerCode: draft.plannerCode.trim(),
        });
        setDraft(draftOf(next));
        toast.success('Settings saved.');
      } catch (err) {
        onSaveError(err);
      }
      return;
    }
    const next = {
      jobCap: capError(draft.jobCap) ?? undefined,
      monthlyCap: capError(draft.monthlyCap) ?? undefined,
      connection:
        claude && !draft.anthropicConnectionId
          ? 'Choose an Anthropic connection.'
          : undefined,
      rendersPerDesign: countError(draft.rendersPerDesign, 100) ?? undefined,
      dailyRenders: countError(draft.dailyRenders, 10000) ?? undefined,
      studioDailyStarts:
        countError(draft.studioDailyStarts, 10000) ?? undefined,
      studioHourlyStarts:
        countError(draft.studioHourlyStarts, 1000, 1) ?? undefined,
    };
    setErrors(next);
    if (
      next.jobCap ||
      next.monthlyCap ||
      next.connection ||
      next.rendersPerDesign ||
      next.dailyRenders ||
      next.studioDailyStarts ||
      next.studioHourlyStarts
    )
      return;
    try {
      const result = await save({
        modelEngine: draft.modelEngine,
        anthropicConnectionId: draft.anthropicConnectionId,
        jobCapUsd: Number(draft.jobCap),
        monthlyCapUsd: Number(draft.monthlyCap),
        publicPlannerEnabled: settings.publicPlannerEnabled,
        publicRendersPerDesign: Number(draft.rendersPerDesign.trim()),
        publicDailyRenders: Number(draft.dailyRenders.trim()),
        studioDailyStarts: Number(draft.studioDailyStarts.trim()),
        studioHourlyStarts: Number(draft.studioHourlyStarts.trim()),
        ...(codeDirty ? { plannerCode: draft.plannerCode.trim() } : {}),
      });
      setDraft(draftOf(result));
      toast.success('Settings saved.');
    } catch (err) {
      onSaveError(err);
    }
  };

  return (
    <Card>
      <CardContent className="flex flex-col py-2">
        <FormRow label="Model engine" required>
          <SearchSelect
            id="p3-model-engine"
            ariaLabel="Model engine"
            options={ENGINE_OPTIONS}
            value={draft.modelEngine}
            onChange={(v) =>
              edit({ modelEngine: v as Planner3dEngine }, 'connection')
            }
            className="w-full sm:max-w-xs"
          />
        </FormRow>
        {claude && (
          <FormRow label="Anthropic connection" required>
            <div className="flex flex-col gap-1.5">
              {noConnection ? (
                <Alert variant="warning" appearance="light" size="sm">
                  <AlertIcon>
                    <TriangleAlert />
                  </AlertIcon>
                  <AlertTitle>
                    No Anthropic connection yet.{' '}
                    <Link href="/settings/integrations" className="underline">
                      Add one in Integrations
                    </Link>
                  </AlertTitle>
                </Alert>
              ) : (
                <SearchSelect
                  id="p3-anthropic-connection"
                  ariaLabel="Anthropic connection"
                  options={connectionOptions}
                  value={draft.anthropicConnectionId}
                  onChange={(v) =>
                    edit({ anthropicConnectionId: v || null }, 'connection')
                  }
                  placeholder="Choose a connection"
                  className="w-full sm:max-w-xs"
                />
              )}
              {errors.connection && !noConnection && (
                <p className="text-xs text-destructive">{errors.connection}</p>
              )}
            </div>
          </FormRow>
        )}
        <FormRow label="Spend cap per job (US$)" required>
          <div className="flex flex-col gap-1.5">
            <Input
              id="p3-job-cap"
              inputMode="decimal"
              className="w-full sm:max-w-xs"
              value={draft.jobCap}
              onChange={(e) => edit({ jobCap: e.target.value }, 'jobCap')}
              aria-invalid={!!errors.jobCap}
            />
            {errors.jobCap && (
              <p className="text-xs text-destructive">{errors.jobCap}</p>
            )}
          </div>
        </FormRow>
        <FormRow label="Monthly spend cap (US$)" required>
          <div className="flex flex-col gap-1.5">
            <Input
              id="p3-monthly-cap"
              inputMode="decimal"
              className="w-full sm:max-w-xs"
              value={draft.monthlyCap}
              onChange={(e) => edit({ monthlyCap: e.target.value }, 'monthlyCap')}
              aria-invalid={!!errors.monthlyCap}
            />
            {errors.monthlyCap && (
              <p className="text-xs text-destructive">{errors.monthlyCap}</p>
            )}
          </div>
        </FormRow>
        {(
          [
            ['studioStaffEnabled', 'Designer for sales staff'],
            ['studioPublicEnabled', 'Public designer page'],
          ] as const
        ).map(([field, label]) => (
          <FormRow key={field} label={label}>
            <Switch
              id={`p3-${field}`}
              aria-label={label}
              checked={settings[field]}
              disabled={saving}
              onCheckedChange={(checked) =>
                void onStudioSwitch(field, label, checked === true)
              }
            />
          </FormRow>
        ))}
        {(settings.studioStaffEnabled || settings.studioPicturesEnabled) && (
          <>
            {settings.geminiConnections.length > 0 && (
              <ChangeHint id="planner3d-ai-pictures">
                New: AI room pictures.
              </ChangeHint>
            )}
            <FormRow label="Gemini connection">
              {settings.geminiConnections.length === 0 ? (
                <Alert variant="warning" appearance="light" size="sm">
                  <AlertIcon>
                    <TriangleAlert />
                  </AlertIcon>
                  <AlertTitle>
                    <span>No Gemini connection yet.</span>{' '}
                    <Link
                      href="/settings/integrations"
                      className={`underline ${COARSE_HIT_TARGET_CLASS}`}
                    >
                      Add one
                    </Link>
                  </AlertTitle>
                </Alert>
              ) : (
                <SearchSelect
                  id="p3-gemini-connection"
                  ariaLabel="Gemini connection"
                  options={settings.geminiConnections.map((c) => ({
                    value: c.id,
                    label: c.name,
                  }))}
                  value={settings.geminiConnectionId}
                  disabled={saving}
                  onChange={(v) =>
                    void saveStudio(
                      { geminiConnectionId: v || null },
                      'Gemini connection saved.',
                    )
                  }
                  placeholder="Choose a connection"
                  className="h-auto min-h-8.5 w-full py-1.5 text-start sm:max-w-xs [&>span]:whitespace-normal [&>span]:break-words"
                />
              )}
            </FormRow>
            <FormRow label="AI room pictures">
              <Switch
                id="p3-studioPicturesEnabled"
                aria-label="AI room pictures"
                checked={settings.studioPicturesEnabled}
                disabled={
                  saving ||
                  (!settings.studioPicturesEnabled &&
                    !settings.geminiConnectionId)
                }
                onCheckedChange={(checked) =>
                  void onStudioSwitch(
                    'studioPicturesEnabled',
                    'AI room pictures',
                    checked === true,
                  )
                }
              />
            </FormRow>
            <FormRow label="AI pictures this month">
              {settings.picturesThisMonth}
            </FormRow>
            <FormRow label="AI picture cost this month (estimate)">
              {formatUsd(settings.picturesSpentThisMonthUsd)}
            </FormRow>
          </>
        )}
        <FormRow label="Public bathroom planner">
          <Switch
            id="p3-public-planner"
            aria-label="Public bathroom planner"
            checked={settings.publicPlannerEnabled}
            disabled={saving}
            onCheckedChange={(checked) =>
              void onPublicPlanner(checked === true)
            }
          />
        </FormRow>
        <FormRow label="Planner link code">
          <div className="flex flex-col gap-1.5">
            <Input
              id="p3-planner-code"
              aria-label="Planner link code"
              className="w-full sm:max-w-xs"
              maxLength={32}
              value={draft.plannerCode}
              onChange={(e) => edit({ plannerCode: e.target.value }, 'plannerCode')}
              aria-invalid={!!errors.plannerCode}
            />
            {errors.plannerCode && (
              <p className="text-xs text-destructive">{errors.plannerCode}</p>
            )}
          </div>
        </FormRow>
        {(
          [
            ['rendersPerDesign', 'p3-renders-per-design', 'Renders per design'],
            ['dailyRenders', 'p3-daily-renders', 'Renders per day'],
            [
              'studioDailyStarts',
              'p3-studio-daily-starts',
              'Public designs per day',
            ],
            [
              'studioHourlyStarts',
              'p3-studio-hourly-starts',
              'Public designs per hour, per connection',
            ],
          ] as const
        ).map(([field, id, label]) => (
          <FormRow key={field} label={label} required>
            <div className="flex flex-col gap-1.5">
              <Input
                id={id}
                aria-label={label}
                inputMode="numeric"
                className="w-full sm:max-w-xs"
                value={draft[field]}
                onChange={(e) => edit({ [field]: e.target.value }, field)}
                aria-invalid={!!errors[field]}
              />
              {errors[field] && (
                <p className="text-xs text-destructive">{errors[field]}</p>
              )}
            </div>
          </FormRow>
        ))}
        {!settings.workerConfigured && (
          <FormRow label="Sample renders on the public page">
            <Switch
              id="p3-sample-renders"
              aria-label="Sample renders on the public page"
              checked={settings.stubRendersOnPublicPage}
              disabled={saving}
              onCheckedChange={(checked) =>
                void onSampleRenders(checked === true)
              }
            />
          </FormRow>
        )}
        <FormRow label="Spent this month">
          {formatUsd(settings.spentThisMonthUsd)}
        </FormRow>
        <div className="py-3.5">
          <Button
            onClick={() => void onSave()}
            disabled={saving || !dirty || (noConnection && !codeOnly)}
          >
            Save settings
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
