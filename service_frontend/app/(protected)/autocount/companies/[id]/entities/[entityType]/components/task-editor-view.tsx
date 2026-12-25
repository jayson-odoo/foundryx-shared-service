'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import {
  CalendarClock,
  CircleCheck,
  Database,
  History,
  LoaderCircleIcon,
  Pause,
  Play,
  Send,
  SlidersHorizontal,
  TriangleAlert,
} from 'lucide-react';
import { useForm } from 'react-hook-form';
import { toast } from '@/lib/toast';
import type { FxIconRef } from '@/components/fx/icons';
import { Container } from '@/components/common/container';
import { Alert, AlertIcon, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Form } from '@/components/ui/form';
import { ResourceForm, type ResourceFormConfig } from '@/components/platform/resource-form';
import type { ResourceAction } from '@/components/platform/resource-list';
import { ResourceList } from '@/components/platform/resource-list';
import { StatusBadge } from '@/components/platform/status-badge';
import { useAutocountCompany } from '@/hooks/use-autocount-company';
import { useCan } from '@/hooks/use-can';
import { useDatetime } from '@/hooks/use-datetime';
import {
  useAutocountApiConnections,
  useAutocountEtlTask,
  useAutocountSqlConnections,
  useAutocountSqlSchema,
  useEtlTaskLifecycle,
  useEtlTaskPreview,
  useHttpPreview,
  useLineFetcher,
  useSqlPreview,
} from '@/hooks/use-autocount-etl';
import { useAutocountMapping, useAutocountMappingPresets } from '@/hooks/use-autocount-mapping';
import { usePreviewColumnsMap, useSetDeliveryMode } from '@/hooks/use-autocount-pull';
import {
  alertDraftOf,
  alertSettingsOf,
  type AutocountAlertDraft,
  HTTP_PRESETS,
  isDocumentEntity,
  mappingSourceColumns,
  mappingSourceColumnsForTask,
  mergeTaskEcho,
  validateAlertDraft,
} from '@/lib/autocount-etl';
import { dateKey } from '@/lib/datetime';
import { useFollowEtlRun } from '@/hooks/use-follow-etl-run';
import { autocountService } from '@/services/autocount-service';
import type {
  AutocountEtlRunStart,
  AutocountEtlSourceConfig,
  AutocountEtlStatus,
  AutocountEtlTask,
  AutocountOpenIncident,
} from '@/types/autocount';
import { ClampedText } from '@/components/platform/clamped-text';
import { OneLineAlert } from '@/components/platform/one-line-alert';
import {
  AC_COMPANIES_MANAGE,
  AC_COMPANIES_PATH,
  AC_ETL_STATUS_REGISTRY,
  AC_SYNC_READ,
  AC_SYNC_RUN,
  acCompanyHref,
  entityLabel,
  isHttpOnlyEntity,
  sendStatusLine,
  taskLastRunDelivery,
  type AcTaskTab,
} from '../../../../../components/autocount-meta';
import { useAutocountRunsListConfig } from '../../../../components/use-runs-list-config';
import { useAcDone } from '../../../../components/use-ac-done';
import { MappingEditorBody } from '../mapping/components/mapping-editor-body';
import { useMappingResetAction } from '../mapping/components/mapping-reset-action';
import { useMappingDraft } from '../mapping/components/use-mapping-draft';
import { ActivateTab } from './activate-tab';
import {
  SourceTab,
  type LockedApiConnection,
  type LockedConnection,
  type SourceKind,
} from './source-tab';
import { ScheduleTab } from './schedule-tab';

/** Other Action icons under the Foundryx UIUX switch (one icon per meaning). */
const AC_TASK_FX_ICONS: Record<string, FxIconRef> = {
  'run-now': <Play aria-hidden="true" className="size-[18px]" />,
  pause: <Pause aria-hidden="true" className="size-[18px]" />,
  resume: <Play aria-hidden="true" className="size-[18px]" />,
  'reset-to-preset': 'refresh',
};

export interface TaskEditorViewProps {
  companyId: string;
  entityType: string;
  /** Tab to open (the entities list deep-links Mapping; default Query). */
  initialTab?: AcTaskTab;
}

/** Plan 33 (AC-33-13) - the incident banner under the header. Its own
 * component so the datetime hook only mounts while an incident is open. */
function IncidentBanner({
  incident,
  onViewRuns,
}: {
  incident: AutocountOpenIncident;
  onViewRuns: (() => void) | null;
}) {
  const { formatDateTime } = useDatetime();
  const since = formatDateTime(incident.firstFailureAt ?? incident.openedAt);
  const count =
    incident.failedRuns === 0
      ? 'no successful run'
      : `${incident.failedRuns} failed ${incident.failedRuns === 1 ? 'run' : 'runs'}`;
  const error = incident.lastError ? ` Last error: ${incident.lastError}` : '';
  return (
    <OneLineAlert
      variant="destructive"
      appearance="light"
      data-testid="task-incident-banner"
      icon={<TriangleAlert />}
      text={`Failing since ${since} - ${count}.${error}`}
      action={
        onViewRuns && (
          <Button type="button" variant="outline" size="sm" className="shrink-0" onClick={onViewRuns}>
            View runs
          </Button>
        )
      }
    />
  );
}

/** SS-REPUSH-ALL - one line under the header while records wait to be sent. */
function SendStatusBanner({ task }: { task: AutocountEtlTask }) {
  const { formatTime, formatDateTime, timeZone } = useDatetime();
  const line = sendStatusLine(task, (iso) =>
    dateKey(iso, { timeZone }) === dateKey(new Date(), { timeZone })
      ? formatTime(iso)
      : formatDateTime(iso),
  );
  if (!line) return null;
  return (
    <OneLineAlert
      variant={task.sendError ? 'warning' : 'info'}
      appearance="light"
      data-testid="task-send-status"
      // Its number changes by itself: not read out each time, unlike an alert.
      role="note"
      icon={task.sendError ? <TriangleAlert /> : <Send />}
      text={task.sendError ? `${line}. ${task.sendError}` : line}
      keep={`${(task.waitingToSend ?? 0).toLocaleString('en-US')} waiting`}
    />
  );
}

/**
 * The Database-mode task editor (plan 22 §3): ONE surface, five tabs - Query ·
 * Mapping · Schedule · Review & Activate · Runs. Read-only by default, editable
 * under the shell's global Edit toggle; the Query config AND the Mapping rows
 * save through its single dirty-guarded save. Schedule stays disabled until S3;
 * Mapping and Review & Activate open once a query is saved (before that they
 * would be dead-ends), Runs is always there (empty until the task runs).
 */
export function TaskEditorView({ companyId, entityType, initialTab = 'query' }: TaskEditorViewProps) {
  const form = useForm({ mode: 'onTouched' });
  const { can } = useCan();
  const done = useAcDone();
  const { detail } = useAutocountCompany(companyId);
  const editing = useRef(false);
  const [runsKey, setRunsKey] = useState(0);
  const { task, isLoading, notFound, saveError, fieldErrors, save, apply, reload } =
    useAutocountEtlTask(companyId, entityType, editing, runsKey);
  const sqlConnections = useAutocountSqlConnections();
  const apiConnections = useAutocountApiConnections();
  // AC-11-23/27 - re-attach to an already-in-flight preview job after a
  // remount/reload (`task.previewJobId`), never a fresh start.
  const httpPreview = useHttpPreview(task?.previewJobId);
  const mapping = useAutocountMapping(companyId, entityType);
  const draft = useMappingDraft(mapping.view);
  // AC-12-27 - a `sql_db` entity's mapping opens HERE (the Mapping tab), never
  // the standalone `/mapping` page, so "Reset to preset" is mounted on this
  // surface too. The SAME hook + dialog the standalone editor uses, so gating,
  // dirty-guard behaviour (the shell drops every form action while editing)
  // and post-apply hydration cannot drift between the two.
  const mappingReset = useMappingResetAction<AutocountEtlTask>({
    companyId,
    entityType,
    hasPreset: Boolean(mapping.view?.hasPreset),
    onApplied: mapping.applyView,
  });
  const { presets } = useAutocountMappingPresets(companyId, entityType);
  const { fetchLines } = useLineFetcher();
  const etlPreview = useEtlTaskPreview(companyId, entityType, apply, task?.previewJobId);
  const lifecycle = useEtlTaskLifecycle(companyId, entityType, apply);
  const runsConfig = useAutocountRunsListConfig(companyId, { variant: 'task', entityType });
  const columnsProbe = usePreviewColumnsMap();
  const deliveryModeSetter = useSetDeliveryMode();

  // Delivery mode (sprint-5/10, AC-10-11/16) - a STANDALONE choice from the
  // source config (its own PUT, never touching sourceConfig/mapping/
  // resultColumns), but saved alongside the rest through the ONE Save button
  // (the shell's single dirty-guard) - the same pattern the `autocount_read`
  // branch already uses for a call that isn't `save()` either.
  const [deliveryMode, setDeliveryMode] = useState<'push' | 'pull'>('push');
  useEffect(() => {
    setDeliveryMode(task?.deliveryMode ?? 'push');
  }, [task?.deliveryMode]);
  const deliveryModeDirty = deliveryMode !== (task?.deliveryMode ?? 'push');

  // Failure alerts (plan 33, AC-33-15) - saved with the schedule through the
  // SAME config PUT, so the one Save and the shell dirty-guard cover them.
  const [alerts, setAlerts] = useState<AutocountAlertDraft>(() => alertDraftOf(alertSettingsOf(null)));
  const [alertErrors, setAlertErrors] = useState<Record<string, string>>({});
  const savedAlerts = useMemo(() => alertDraftOf(alertSettingsOf(task)), [task]);
  const savedAlertsKey = JSON.stringify(savedAlerts);
  useEffect(() => {
    setAlerts(JSON.parse(savedAlertsKey) as AutocountAlertDraft);
    setAlertErrors({});
  }, [savedAlertsKey]);
  const alertsDirty = JSON.stringify(alerts) !== savedAlertsKey;

  const [config, setConfig] = useState<AutocountEtlSourceConfig | null>(null);
  // The task's Source (sprint-5/08, D13) - API | Database, the ONE place the
  // choice is made. Lifted here (not local to `SourceTab`) so the shell's
  // dirty guard and the derived-impl save both see it.
  const [sourceKind, setSourceKind] = useState<SourceKind>('db');

  // A DB company's task is locked to the company connection (AC-01-19) - the
  // Database branch shows it read-only (`name · database`) instead of the picker.
  const company = detail?.company ?? null;
  const lockedConnection = useMemo<LockedConnection | null>(() => {
    if (!company || company.sourceKind !== 'db') return null;
    const conn = sqlConnections.connections.find((c) => c.id === company.connectionId);
    return {
      id: company.connectionId,
      label: conn ? `${conn.name} · ${conn.database}` : company.databaseName,
    };
  }, [company, sqlConnections.connections]);

  // An http/api company's API branch is locked to the company's OWN
  // connection (sprint-5/08, AC-08-19) - only a `db` company keeps the free
  // cross-tenant picker (AC-08-13: an HTTP task on a DB company may
  // reference ANY open connection of the tenant).
  const lockedApiConnection = useMemo<LockedApiConnection | null>(() => {
    if (!company || (company.sourceKind !== 'http' && company.sourceKind !== 'api')) return null;
    const conn = apiConnections.connections.find((c) => c.id === company.connectionId);
    return {
      id: company.connectionId,
      label: conn?.name ?? company.databaseName ?? company.name,
      auth: conn?.auth ?? (company.sourceKind === 'http' ? 'none' : 'basic'),
    };
  }, [apiConnections.connections, company]);

  // The Source toggle's default per company kind (AC-08-18): `db` -> Database,
  // `http`/`api` -> API. fix/autocount-add-http-only-entity-on-db-company -
  // an HTTP-only entity (today: `stock_balance`, no `sql_db` variant exists
  // or is planned, D4) on a DB company defaults to API too - Database is
  // never a working choice for it (`SourceTab` hides the toggle segment
  // entirely below, mirroring the no-auth-company carve-out).
  const defaultSourceKind: SourceKind =
    company?.sourceKind === 'db' && !isHttpOnlyEntity(entityType) ? 'db' : 'api';

  // The saved config is the dirty BASELINE. A never-configured entity's draft
  // carries `connectionId: null`, so the locked connection (whichever branch
  // applies) is seeded here (not patched after mount): an untouched editor
  // stays clean (no "Discard changes?" on Edit -> Cancel) and the first save
  // carries the company connection without the operator having to notice.
  // The task's saved Source: an `autocount_http` task reads 'api'; a
  // `sql_db` task with a saved query reads 'db' regardless of the company's
  // own default (an already-configured task is never silently re-toggled);
  // a never-configured task falls through to the company default (AC-08-18).
  const baselineSourceKind = useMemo<SourceKind>(() => {
    if (!task) return defaultSourceKind;
    const impl = task.sourceImpl ?? 'sql_db';
    if (impl === 'autocount_http') return 'api';
    // Belt-and-braces (S7-lite P0) - the real fix is normalising every
    // task echo at the service boundary (`normalizeEtlTask`/
    // `normalizePreviewJob`, `autocount-service.real.ts`); `?? ''` here
    // only guards a FUTURE un-normalized echo from crashing the whole page.
    if ((task.sourceConfig.query ?? '').trim()) return 'db';
    return defaultSourceKind;
  }, [defaultSourceKind, task]);

  const baseline = useMemo<AutocountEtlSourceConfig | null>(() => {
    const saved = task?.sourceConfig ?? null;
    if (!saved) return saved;
    // fix/autocount-add-http-only-entity-on-db-company - the lock must match
    // the BASELINE branch, not "whichever lock happens to be set": a `db`
    // company always carries `lockedConnection` (its own SQL connection),
    // but an HTTP-only entity's baseline is 'api' with NO locked API
    // connection (AC-08-13 keeps the free cross-tenant picker for a DB
    // company's HTTP task) - seeding the SQL connection id into a config
    // that is about to render the API branch silently broke `derivedImpl`
    // (it stopped matching any open connection, so a never-configured
    // stock_balance task read as `autocount_read` instead of
    // `autocount_http`).
    const lockId = baselineSourceKind === 'db' ? lockedConnection?.id : lockedApiConnection?.id;
    if (!lockId) return saved;
    return { ...saved, connectionId: saved.connectionId ?? lockId };
  }, [baselineSourceKind, lockedApiConnection, lockedConnection, task?.sourceConfig]);

  // Seed the working config + Source toggle from the baseline. Keyed on the
  // config signature so a background reload with identical values never
  // wipes an edit. Foolproof-UI (AC-08-16): a never-configured task that
  // opens straight onto API (the company's own default, AC-08-18) is
  // pre-filled from its HTTP preset HERE, onto the WORKING config only -
  // never baked into `baseline` itself (unlike the connection lock above).
  // The preset is a genuinely unsaved change: nothing has reached the
  // backend/mock yet, so `configDirty` must read true (a real Save is
  // needed) rather than looking already-clean against a baseline that
  // quietly carried the same values.
  const baselineKey = useMemo(
    () => JSON.stringify({ baseline, baselineSourceKind }),
    [baseline, baselineSourceKind],
  );
  useEffect(() => {
    let seeded = baseline ? { ...baseline } : null;
    if (seeded && baselineSourceKind === 'api' && !seeded.path?.trim() && !(seeded.query ?? '').trim()) {
      const preset = HTTP_PRESETS[entityType];
      if (preset) {
        seeded = {
          ...seeded,
          path: preset.path,
          keyFields: preset.keyFields,
          watermarkField: preset.watermarkField,
          // Mirrors onto the SQL field name too - ScheduleTab's incremental-
          // floor check reads `watermarkColumn` unconditionally (AC-08-19).
          watermarkColumn: preset.watermarkField,
          comparedFields: preset.comparedFields,
          distinctOf: preset.distinctOf,
          // sprint-5/10 S5b-FE (AC-10-40/41) - a preset MAY also pre-fill
          // Lookups/Combine rows (the stock preset ships both); every other
          // preset carries neither, so this is a no-op for them.
          // N2 (review round 1) - `structuredClone`, never the module-level
          // `HTTP_PRESETS` array BY REFERENCE: an in-place edit (Combine
          // editor mutates arrays via `onChange`) would otherwise corrupt
          // the shared preset constant for the rest of the session/every
          // other task that reads it.
          ...(preset.lookups ? { lookups: structuredClone(preset.lookups) } : {}),
          ...(preset.combine ? { combine: structuredClone(preset.combine) } : {}),
        };
      }
    }
    setConfig(seeded);
    setSourceKind(baselineSourceKind);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [baselineKey]);

  const schema = useAutocountSqlSchema(config?.connectionId ?? null);
  const preview = useSqlPreview();
  // A SEPARATE preview instance for a document's line query (plan 22 S5) -
  // its own loading/error/success state, independent of the header preview.
  const linePreview = useSqlPreview();

  const configDirty = useMemo(() => JSON.stringify(config) !== JSON.stringify(baseline), [config, baseline]);
  const sourceKindDirty = sourceKind !== baselineSourceKind;
  const dirty = configDirty || sourceKindDirty || draft.dirty || deliveryModeDirty || alertsDirty;
  useEffect(() => {
    editing.current = dirty;
  }, [dirty]);

  const onChange = useCallback((patch: Partial<AutocountEtlSourceConfig>) => {
    setConfig((prev) => (prev ? { ...prev, ...patch } : prev));
  }, []);

  const onSourceKindChange = useCallback(
    (kind: SourceKind) => {
      setSourceKind(kind);
      preview.reset();
      linePreview.reset();
      httpPreview.reset();
      setConfig((prev) => {
        if (!prev) return prev;
        if (kind === 'db') {
          const id =
            lockedConnection?.id ??
            (sqlConnections.connections.some((c) => c.id === prev.connectionId) ? prev.connectionId : null);
          return { ...prev, connectionId: id };
        }
        const id =
          lockedApiConnection?.id ??
          (apiConnections.connections.some((c) => c.id === prev.connectionId) ? prev.connectionId : null);
        // Foolproof-UI (AC-08-16): a never-configured HTTP-capable entity's
        // Source tab opens pre-filled from its preset the FIRST time API is
        // picked - never overwriting an operator's own already-typed path.
        const preset = !prev.path?.trim() ? HTTP_PRESETS[entityType] : null;
        return {
          ...prev,
          connectionId: id,
          ...(preset
            ? {
                path: preset.path,
                keyFields: preset.keyFields,
                watermarkField: preset.watermarkField,
                watermarkColumn: preset.watermarkField,
                comparedFields: preset.comparedFields,
                distinctOf: preset.distinctOf,
                // sprint-5/10 S5b-FE (AC-10-40/41) - see the mount-time seed
                // effect above for why this is a no-op for every preset but
                // stock_balance. N2 - `structuredClone`, same reference-leak
                // guard as the mount-time seed above.
                ...(preset.lookups ? { lookups: structuredClone(preset.lookups) } : {}),
                ...(preset.combine ? { combine: structuredClone(preset.combine) } : {}),
              }
            : {}),
        };
      });
    },
    [apiConnections.connections, entityType, httpPreview, linePreview, lockedApiConnection, lockedConnection, preview, sqlConnections.connections],
  );

  // The derived source impl (sprint-5/08 D13/plan §2.8): Database -> `sql_db`;
  // API + a no-auth connection -> `autocount_http`; API + a basic-auth
  // connection -> `autocount_read` (the OLD vendor-login entity path - no
  // task at all, saved through `updateEntityConfig` instead of `save()`).
  const derivedApiAuth =
    sourceKind === 'api'
      ? (lockedApiConnection?.auth ??
        apiConnections.connections.find((c) => c.id === config?.connectionId)?.auth ??
        null)
      : null;
  // fix/autocount-add-http-only-entity-on-db-company - an HTTP-only entity
  // (no `sql_db` variant, D4) is NEVER `autocount_read` either: it has no
  // vendor-login route at all (absent from `AC_API_CAPABLE_ENTITY_TYPES`),
  // so its free connection picker already offers ONLY no-auth connections
  // (`apiConnectionOptions` in `source-tab.tsx`). A DB company carries no
  // `lockedApiConnection` (AC-08-13 keeps the picker free), so before the
  // operator has picked one yet `derivedApiAuth` reads `null` - without this
  // the badge/save gate would misread "Database"/`autocount_read` for the
  // brief window before a connection is chosen.
  const derivedImpl: 'sql_db' | 'autocount_http' | 'autocount_read' =
    sourceKind === 'db'
      ? 'sql_db'
      : isHttpOnlyEntity(entityType) || derivedApiAuth === 'none'
        ? 'autocount_http'
        : 'autocount_read';

  // AC-08-20 - Save on the API branch is withheld until a Test succeeded for
  // the config's CURRENT connectionId/path pair (mirrors the SQL branch's
  // server-side "Test a query first" 422, but client-side so the operator
  // never hits it in the first place). Seeded from the SAVED task's own last
  // preview (`resultColumns` non-empty against the SAME saved connection/
  // path) so re-opening an already-tested, already-active task never demands
  // a redundant re-test; an edit to either field simply stops matching the
  // comparison below - no separate "reset" call needed.
  const [httpPreviewedFor, setHttpPreviewedFor] = useState<
    { connectionId: string; path: string } | null
  >(null);
  // Seed-ONLY-when-unset (B1, review round 7): this effect must never
  // overwrite a session value `onHttpPreviewSuccess` already set. It used to
  // run unconditionally on every `task` change, including the `apply()`
  // right below - which re-seeded the SAVED connectionId/path pair over top
  // of a just-tested UNSAVED one (edit path -> Test -> Save enabled -> the
  // apply()'d task echoes back the SAVED pair -> Save disabled again, no
  // message, re-Test loops). A Save always clears `lastPreviewAt`
  // server-side (AC-22-18 parity), so the session value this effect seeds
  // once is never staler than the saved pair it would otherwise re-derive.
  useEffect(() => {
    if (
      task &&
      task.resultColumns.length > 0 &&
      task.sourceConfig.connectionId &&
      task.sourceConfig.path?.trim()
    ) {
      const seeded = {
        connectionId: task.sourceConfig.connectionId,
        path: task.sourceConfig.path,
      };
      setHttpPreviewedFor((prev) => prev ?? seeded);
    }
  }, [task]);
  const onHttpPreviewSuccess = useCallback(
    (target: { connectionId: string; path: string }, previewedTask?: AutocountEtlTask) => {
      setHttpPreviewedFor(target);
      // sprint-5/08 review round 7 - the backend's `preview_http` echoes the
      // task AFTER stamping (`HttpPreview.task`, built off the SAME PUT
      // config the sink Test just proved) as an additive `task` field;
      // `apply()` adopts it directly so `task.lastPreviewAt`/`resultColumns`
      // (Activate's own read) are fresh with no second fetch - closing the
      // race a plain `reload()` had against a concurrent Save (round 6).
      //
      // sprint-5/13 owner repro (2026-09-26) - `mergeTaskEcho` is a second
      // line of defence: a Test-completion echo that (by a FUTURE bug, or
      // an already-in-flight response built before a backend fix landed)
      // omits/nulls `pushGate` must never silently reopen an already-known
      // shut gate - only a fresh GET (`reload()`) is trusted to report a
      // genuine reopen. The one KNOWN cause (`preview_job.py`'s echo
      // dropping the field entirely) is fixed server-side; this stays as
      // a belt-and-braces guard, never a substitute for that fix.
      if (previewedTask) apply(mergeTaskEcho(task, previewedTask));
    },
    [apply, task],
  );
  const httpPreviewValid = Boolean(
    config &&
      httpPreviewedFor &&
      httpPreviewedFor.connectionId === (config.connectionId ?? '') &&
      httpPreviewedFor.path === (config.path ?? ''),
  );

  const onSave = useCallback(async (): Promise<boolean> => {
    if (!config) return false;
    if (derivedImpl === 'autocount_read') {
      // The vendor-login path (sprint-5/08 D13): no task, no mapping draft to
      // fold in - a bare entity-config PATCH, mirroring the old
      // `EntitySourceDialog`'s save.
      try {
        await autocountService.updateEntityConfig(companyId, entityType, {
          sourceImpl: 'autocount_read',
        });
      } catch (error) {
        toast.error(error instanceof Error ? error.message : 'That source could not be saved.');
        return false;
      }
      done('Task saved.', { what: `${entityLabel(entityType)} task saved`, forWhom: detail?.company.name });
      reload();
      return true;
    }
    if (configDirty || sourceKindDirty || alertsDirty) {
      // Plan 33 - an empty/out-of-range alert field blocks the save with that
      // field's error; an alert-only change sends no source config at all, so
      // the source is never re-previewed and the activation gate is untouched.
      const checked = validateAlertDraft(alerts);
      setAlertErrors(checked.errors);
      if (!checked.settings) return false;
      const sourcePart = configDirty || sourceKindDirty;
      const ok = await save(
        sourcePart ? { ...config, query: (config.query ?? '').trim() } : null,
        sourcePart ? derivedImpl : undefined,
        checked.settings,
      );
      if (!ok) return false;
      // A document entity's FIRST clean config save seeds its field mapping
      // server-side (`seed_document_mapping`) - the Mapping tab's own hook
      // mounted before that seed existed (its 404 latched `notFound=true`),
      // so it never sees the new rows without an explicit reload.
      //
      // SF1 (final reviewer pass) - but ONLY when the mapping draft is
      // CLEAN. `mapping.save()` below already sets the fresh view itself
      // (`useAutocountMapping.save` calls `setView(next)`) - reloading here
      // TOO when the draft is also dirty fires a second, redundant, RACY
      // refetch that can resolve in either order against the save's own
      // state update.
      if (!draft.dirty) {
        mapping.reload();
      }
    }
    if (draft.dirty) {
      const problem = draft.validate();
      if (problem) {
        toast.error(problem);
        return false;
      }
      const { rows, lineRows } = draft.writeRowsForSave();
      const ok = await mapping.save(rows, lineRows);
      if (!ok) return false;
    }
    if (deliveryModeDirty) {
      // Read the outcome off the RESOLVED value, never off
      // `deliveryModeSetter.error`/`.fieldErrors` - this callback closed
      // over the hook's return object from its OWN render, so those two
      // would still read their pre-call (stale) values here even though
      // `save()` just updated them (sprint-5/13 fix - the generic
      // fallback text used to reach the toast with the specific
      // `deliveryMode` 422 message dropped on the floor).
      const result = await deliveryModeSetter.save(companyId, entityType, deliveryMode);
      if (!result.ok) {
        toast.error(result.fieldErrors.deliveryMode || result.message);
        return false;
      }
      reload();
    }
    done('Task saved.', { what: `${entityLabel(entityType)} task saved`, forWhom: detail?.company.name });
    return true;
  }, [
    alerts,
    alertsDirty,
    companyId,
    config,
    configDirty,
    deliveryMode,
    deliveryModeDirty,
    deliveryModeSetter,
    derivedImpl,
    detail?.company.name,
    done,
    draft,
    entityType,
    mapping,
    reload,
    save,
    sourceKindDirty,
  ]);

  const onCancel = useCallback(() => {
    setConfig(baseline ? { ...baseline } : null);
    setSourceKind(baselineSourceKind);
    setDeliveryMode(task?.deliveryMode ?? 'push');
    setAlerts(savedAlerts);
    setAlertErrors({});
    // B1 round 8 - re-derive the previewed pair from the baseline task rather
    // than leaving it pointed at whatever was Tested during the discarded
    // edit. Without this, Save on the SAVED, already-proved config stays
    // disabled after a Cancel that follows an edit + Test on a different
    // path (the seed-once effect above never re-fires - `prev` is non-null).
    setHttpPreviewedFor(
      task && task.resultColumns.length > 0 && task.sourceConfig.connectionId && task.sourceConfig.path?.trim()
        ? { connectionId: task.sourceConfig.connectionId, path: task.sourceConfig.path }
        : null,
    );
    draft.reset();
  }, [baseline, baselineSourceKind, draft, savedAlerts, task]);

  const rereadRuns = useCallback(() => setRunsKey((k) => k + 1), []);
  const followRun = useFollowEtlRun(companyId, rereadRuns);
  const onRan = useCallback(
    (started?: AutocountEtlRunStart) => {
      rereadRuns();
      if (!started) return;
      const what = entityLabel(entityType);
      const forWhom = detail?.company.name;
      if (started.status !== 'pending' && started.status !== 'running') {
        const waiting = started.task.waitingToSend ?? 0;
        if (waiting > 0) {
          const count = waiting.toLocaleString('en-US');
          done(`Run done, ${count} waiting to be sent.`, {
            what: `${what} run done, ${count} waiting to be sent`,
            forWhom,
          });
        } else {
          done('Run finished.', { what: `${what} run finished`, forWhom });
        }
        return;
      }
      done('Run started.', { what: `${what} run started`, forWhom });
      followRun(entityType, started.jobId);
    },
    [detail?.company.name, done, entityType, followRun, rereadRuns],
  );

  // The Mapping tab's source picker: the saved query's columns, plus a preview
  // run this session, plus whatever the rows already reference (AC-22-09).
  const previewColumns = useMemo(
    () => (preview.state.status === 'success' ? preview.state.preview.columns.map((c) => c.name) : []),
    [preview.state],
  );
  // Source-column name -> reported type, from the SAME preview - drives the
  // Mapping tab's `status` seed-formula pre-fill (S5 review SHOULD-FIX 4c).
  // Empty until a preview has been run this session; a missing type simply
  // skips the seed (never guessed).
  const columnTypes = useMemo(
    () =>
      preview.state.status === 'success'
        ? Object.fromEntries(preview.state.preview.columns.map((c) => [c.name, c.type]))
        : {},
    [preview.state],
  );
  // A combine-carrying task's own COMBINED preview columns this session
  // (sprint-5/10 S5b-FE, AC-10-82) - `httpPreview.state.preview.columns` is
  // the combined shape whenever the last Test carried `combine` (the Source
  // tab always sends it once the task has one); feeds
  // `mappingSourceColumnsForTask` below, never the Source tab's OWN pickers
  // (those read `httpPreviewColumns` in `source-tab.tsx`, staying
  // PRE-combine).
  const combinedPreviewColumns = useMemo(
    () =>
      httpPreview.state.status === 'success'
        ? httpPreview.state.preview.columns.map((c) => c.name)
        : [],
    [httpPreview.state],
  );
  const sourceColumns = useMemo(
    () =>
      mappingSourceColumnsForTask({
        resultColumns: task?.resultColumns ?? [],
        combineOutputColumns: task?.combineOutputColumns ?? [],
        previewColumns,
        combinedPreviewColumns,
        mappedPaths: draft.header.rows.map((r) => r.sourcePath),
      }),
    [
      combinedPreviewColumns,
      draft.header.rows,
      previewColumns,
      task?.combineOutputColumns,
      task?.resultColumns,
    ],
  );

  // The Mapping tab's LINE source picker (sprint-5/02, AC-02-02/06) - the
  // task's persisted `line_result_columns` (via the mapping view's
  // `lineAcFields`), plus this session's line preview, plus whatever the
  // line rows already reference.
  const linePreviewColumns = useMemo(
    () => (linePreview.state.status === 'success' ? linePreview.state.preview.columns.map((c) => c.name) : []),
    [linePreview.state],
  );
  const lineColumnTypes = useMemo(
    () =>
      linePreview.state.status === 'success'
        ? Object.fromEntries(linePreview.state.preview.columns.map((c) => [c.name, c.type]))
        : {},
    [linePreview.state],
  );
  const lineSourceColumns = useMemo(
    () =>
      mappingSourceColumns(
        mapping.view?.lineAcFields ?? [],
        linePreviewColumns,
        draft.line?.rows.map((r) => r.sourcePath) ?? [],
      ),
    [draft.line, linePreviewColumns, mapping.view?.lineAcFields],
  );

  // The Simulate dialog's document mode (AC-02-22) - the header query's last
  // Test-query preview rows + a per-header line fetch bound to `:doc_key`.
  const headerPreviewRows = useMemo(
    () => (preview.state.status === 'success' ? preview.state.preview.rows : []),
    [preview.state],
  );
  const onFetchLines = useCallback(
    async (docKey: string) => {
      if (!config?.connectionId || !config.lineQuery) return [];
      const result = await fetchLines(config.connectionId, config.lineQuery, docKey);
      return result.rows;
    },
    [config?.connectionId, config?.lineQuery, fetchLines],
  );
  const onUsePreset = useCallback(
    (preset: import('@/types/autocount').AutocountMappingPreset) => {
      onChange({
        query: preset.headerQuery,
        lineQuery: preset.lineQuery,
        keyColumns: preset.keyColumns,
        watermarkColumn: preset.watermarkColumn,
        docDateColumn: preset.docDateColumn,
        fromDate: preset.fromDate,
        filterFormula: preset.filterFormula,
      });
    },
    [onChange],
  );

  const resourceConfig = useMemo<ResourceFormConfig<AutocountEtlTask> | null>(() => {
    if (!task || !config) return null;
    const companyName = detail?.company.name;
    const label = entityLabel(entityType);
    // A query/endpoint with no key columns cannot mint source_refs - shown
    // as a prerequisite warning (foolproof), never a silent later failure.
    // AC-10-80 (S1 review round 1 fix) - a combine-carrying task's key
    // fields are DERIVED from `combine.groupBy` (the Key fields picker
    // itself locks to read-only chips the moment one is set, `SourceTab`'s
    // `combineKeyLocked`) - never "missing" just because the operator has
    // not separately typed them into a picker that no longer accepts input.
    const combineKeyed = (config.combine?.groupBy?.length ?? 0) > 0;
    const keysMissing =
      !combineKeyed &&
      (sourceKind === 'db'
        ? (config.query ?? '').trim().length > 0 && config.keyColumns.length === 0
        : Boolean(config.path?.trim()) && (config.keyFields?.length ?? 0) === 0);
    // Belt-and-braces (S7-lite P0, same rationale as `baselineSourceKind`
    // above) - `?? ''` guards a future un-normalized task echo; the real
    // fix is the service-boundary normalizer.
    const querySaved =
      (task.sourceConfig.query ?? '').trim().length > 0 || Boolean(task.sourceConfig.path?.trim());
    const status = task.etlStatus as AutocountEtlStatus;
    // AC-08-28 - a task demoted back to draft by a source change (impl,
    // connection, or path) keeps its `activatedAt` stamp, so a draft task
    // that HAS one was active before this save - never a fresh, never-run task.
    const revertedBySourceChange = status === 'draft' && Boolean(task.activatedAt);
    // AC-08-18: derived from the WORKING Source-tab state (`derivedImpl`),
    // never the saved task alone - a never-configured task's `sourceImpl` is
    // absent, so reading `task.sourceImpl` straight would badge "Database"
    // even on an `http` company's freshly-opened, never-saved editor.
    const sourceBadgeLabel = derivedImpl === 'autocount_http' ? 'Open API' : 'Database';
    const lastRunDelivery = taskLastRunDelivery(task);

    // The lifecycle in the form "…" so it is reachable from every tab; the
    // Review & Activate tab carries the same buttons beside the preview.
    const actions: ResourceAction<AutocountEtlTask>[] = [
      {
        id: 'run-now',
        label: 'Run now',
        icon: Play,
        surfaces: { form: true },
        permission: AC_SYNC_RUN,
        isVisible: () => status === 'active',
        isDisabled: () => lifecycle.busy !== null,
        run: async () => {
          const started = await lifecycle.runNow();
          if (started) onRan(started);
        },
      },
      {
        id: 'pause',
        label: 'Pause',
        icon: Pause,
        surfaces: { form: true },
        permission: AC_COMPANIES_MANAGE,
        isVisible: () => status === 'active',
        isDisabled: () => lifecycle.busy !== null,
        // Fix round 1 item 15: Pause is reversible with a single click
        // (Resume, right below, has never had a confirm) - a run already in
        // progress finishes regardless, so there's nothing destructive to
        // gate. Genuinely not a delete/detach action, so it drops `confirm`
        // entirely rather than moving to the grace-window engine.
        run: async () => {
          if (await lifecycle.pause()) {
            done('Task paused.', { what: `${label} task paused`, forWhom: companyName });
          }
        },
      },
      {
        id: 'resume',
        label: 'Resume',
        icon: Play,
        surfaces: { form: true },
        permission: AC_COMPANIES_MANAGE,
        isVisible: () => status === 'paused',
        isDisabled: () => lifecycle.busy !== null,
        run: async () => {
          if (await lifecycle.resume()) {
            done('Task resumed.', { what: `${label} task resumed`, forWhom: companyName });
          }
        },
      },
      mappingReset.action,
    ];

    return {
      breadcrumb: [
        { label: 'AutoCount' },
        { label: 'Companies', href: AC_COMPANIES_PATH },
        ...(companyName ? [{ label: companyName, href: acCompanyHref(companyId) }] : []),
        { label },
      ],
      backHref: acCompanyHref(companyId),
      // This route lives under the company detail page (not its own list),
      // so the sidebar-derived noun would resolve to "company" (AC-DLA-35
      // fix round 1) - override with the actual entity being saved.
      entityNoun: 'task',
      title: label,
      subtitle: (
        <span className="flex flex-wrap items-center gap-2">
          {companyName && <span>{companyName}</span>}
          <Badge variant="secondary" appearance="light">
            <Database className="size-3" />
            {sourceBadgeLabel}
          </Badge>
          <StatusBadge status={status} registry={AC_ETL_STATUS_REGISTRY} />
          {task.lastRunError && (
            <Badge
              variant={lastRunDelivery?.tone ?? 'destructive'}
              appearance="light"
              size="sm"
              className="min-w-0 max-w-full"
              data-testid="task-header-error"
            >
              {/* SS-KNOCKOFFS-NULL-KEY 2b - the same label as the Activate
                  banner and the Runs list (shared `taskLastRunDelivery`). */}
              <ClampedText text={lastRunDelivery?.label ?? 'Last run failed'} lines={1} />
            </Badge>
          )}
        </span>
      ),
      banner: ({ setActiveTab }) => {
        const incident = task.openIncident ? (
          <IncidentBanner
            incident={task.openIncident}
            onViewRuns={can(AC_SYNC_READ) ? () => setActiveTab('runs') : null}
          />
        ) : null;
        if (sendStatusLine(task, (iso) => iso) === null) return incident;
        return (
          <div className="flex flex-col gap-2" data-testid="task-banners">
            {incident}
            <SendStatusBanner task={task} />
          </div>
        );
      },
      tabs: [
        {
          id: 'query',
          label: 'Source',
          icon: Database,
          render: ({ editing }) => (
            <div className="flex flex-col gap-4 py-2">
              {saveError && (
                <Alert variant="destructive" appearance="light" data-testid="task-save-error">
                  <AlertIcon>
                    <TriangleAlert />
                  </AlertIcon>
                  <AlertTitle>{saveError}</AlertTitle>
                </Alert>
              )}
              {keysMissing && (
                <Alert variant="warning" appearance="light" data-testid="task-keys-missing">
                  <AlertIcon>
                    <TriangleAlert />
                  </AlertIcon>
                  <AlertTitle>No key columns picked yet.</AlertTitle>
                </Alert>
              )}
              <SourceTab
                editing={editing}
                entityType={entityType}
                sourceKind={sourceKind}
                onSourceKindChange={onSourceKindChange}
                config={config}
                onChange={onChange}
                connections={sqlConnections.connections}
                connectionsLoading={sqlConnections.isLoading}
                lockedConnection={lockedConnection}
                schema={schema}
                preview={preview}
                linePreview={linePreview}
                fieldErrors={fieldErrors}
                presets={presets}
                onUsePreset={onUsePreset}
                onServerTest={mapping.testFormula}
                apiConnections={apiConnections.connections}
                apiConnectionsLoading={apiConnections.isLoading}
                lockedApiConnection={lockedApiConnection}
                httpPreview={httpPreview}
                companyId={companyId}
                pageRunHint={task?.pageRunHint ?? null}
                onHttpPreviewSuccess={onHttpPreviewSuccess}
                columnsProbe={columnsProbe}
                onCombineFormulaTest={mapping.testFormula}
              />
            </div>
          ),
        },
        {
          id: 'mapping',
          label: 'Mapping',
          icon: SlidersHorizontal,
          disabled: !querySaved,
          render: ({ editing }) => (
            <div className="py-2">
              {mapping.isLoading && !mapping.view ? (
                <div className="flex items-center justify-center py-12 text-muted-foreground">
                  <LoaderCircleIcon className="size-5 animate-spin" />
                </div>
              ) : mapping.notFound || !mapping.view ? (
                <Alert variant="destructive" appearance="light" data-testid="task-mapping-error">
                  <AlertIcon>
                    <TriangleAlert />
                  </AlertIcon>
                  <AlertTitle>The mapping could not be loaded.</AlertTitle>
                </Alert>
              ) : (
                <MappingEditorBody
                  editing={editing}
                  draft={draft}
                  saveError={mapping.saveError}
                  sourceMode="column"
                  sourceOptions={sourceColumns}
                  lineSourceOptions={lineSourceColumns}
                  onServerTest={mapping.testFormula}
                  onSimulate={mapping.simulate}
                  entityLabel={label}
                  entityType={entityType}
                  columnTypes={columnTypes}
                  lineColumnTypes={lineColumnTypes}
                  headerPreviewRows={headerPreviewRows}
                  headerKeyColumns={config.keyColumns}
                  onFetchLines={isDocumentEntity(entityType) ? onFetchLines : undefined}
                />
              )}
            </div>
          ),
        },
        {
          id: 'schedule',
          label: 'Schedule',
          icon: CalendarClock,
          disabled: !querySaved,
          render: ({ editing }) => (
            <div className="py-2">
              <ScheduleTab
                editing={editing}
                entityType={entityType}
                config={config}
                onChange={onChange}
                task={task}
                // The delivery-mode PUT's own 422 (`deliveryModeSetter`) is a
                // SEPARATE save from the config PUT's `fieldErrors` - merged
                // here (never colliding keys) so a rejected `deliveryMode`
                // switch renders inline the same way any other field does,
                // read fresh at render time (unlike the toast above, this is
                // never stale - `deliveryModeSetter` here is the CURRENT
                // render's hook return).
                fieldErrors={{ ...fieldErrors, ...deliveryModeSetter.fieldErrors, ...alertErrors }}
                deliveryMode={deliveryMode}
                onDeliveryModeChange={setDeliveryMode}
                alerts={alerts}
                onAlertsChange={setAlerts}
              />
            </div>
          ),
        },
        {
          id: 'activate',
          label: 'Review & Activate',
          icon: CircleCheck,
          disabled: !querySaved,
          render: ({ setActiveTab }) => (
            <div className="flex flex-col gap-4 py-2">
              {revertedBySourceChange && (
                <Alert variant="warning" appearance="light" data-testid="task-source-reverted">
                  <AlertIcon>
                    <TriangleAlert />
                  </AlertIcon>
                  <AlertTitle>
                    Changing the source returned this task to draft - test and re-activate to
                    resume syncing.
                  </AlertTitle>
                </Alert>
              )}
              <ActivateTab
                company={detail?.company ?? null}
                task={task}
                configDirty={dirty}
                preview={etlPreview}
                lifecycle={lifecycle}
                onRan={onRan}
                onViewRuns={can(AC_SYNC_READ) ? () => setActiveTab?.('runs') : null}
                entities={detail?.entities ?? []}
                reloadTask={reload}
              />
            </div>
          ),
        },
        // Backend split (S2 review SHOULD-FIX 7): reading run history is
        // gated `autocount.sync.read` on the server (GET .../etl-task/runs)
        // - a DIFFERENT resource than the page's own `companies.manage`, so
        // it is omitted entirely rather than shown disabled (foolproof-UI:
        // only offer valid options).
        ...(can(AC_SYNC_READ)
          ? [
              {
                id: 'runs' as const,
                label: 'Runs',
                icon: History,
                render: () => (
                  <div className="py-2">
                    <ResourceList key={runsKey} config={runsConfig} hideHeader />
                  </div>
                ),
              },
            ]
          : []),
      ],
      initialTabId: initialTab,
      // Foundryx UIUX switch only (slice W5-AC-SETUP); ignored while off. An
      // active task's red action is Run now, a paused one's is Resume; Edit,
      // Pause and Reset to preset sit beside it as icon actions. Any other
      // state has no red action at rest (Activate lives on its own tab).
      fx: {
        mainActionId: status === 'active' ? 'run-now' : status === 'paused' ? 'resume' : undefined,
        fullLabel: () =>
          status === 'active'
            ? `Run ${label} sync now${companyName ? ` for ${companyName}` : ''}`
            : `Resume ${label} sync${companyName ? ` for ${companyName}` : ''}`,
        iconFor: AC_TASK_FX_ICONS,
        moreActionIds: ['reset-to-preset'],
        discardName: `${label} task`,
      },
      actions,
      actionRows: [task],
      editable: true,
      editPermission: AC_COMPANIES_MANAGE,
      isDirty: dirty,
      // AC-08-20 - withheld until Test proved the CURRENT path/connectionId
      // pair; never affects the Database branch (`derivedImpl !==
      // 'autocount_http'` there).
      saveDisabled: derivedImpl === 'autocount_http' && !httpPreviewValid,
      onSave,
      onCancel,
    };
  }, [
    alertErrors,
    alerts,
    apiConnections.connections,
    apiConnections.isLoading,
    can,
    columnTypes,
    columnsProbe,
    companyId,
    config,
    deliveryMode,
    deliveryModeSetter.fieldErrors,
    derivedImpl,
    detail,
    dirty,
    done,
    draft,
    entityType,
    etlPreview,
    fieldErrors,
    headerPreviewRows,
    httpPreview,
    httpPreviewValid,
    initialTab,
    lifecycle,
    lineColumnTypes,
    linePreview,
    lineSourceColumns,
    lockedApiConnection,
    lockedConnection,
    mapping,
    mappingReset.action,
    onCancel,
    onChange,
    onFetchLines,
    onHttpPreviewSuccess,
    onRan,
    onSave,
    onSourceKindChange,
    onUsePreset,
    presets,
    preview,
    reload,
    runsConfig,
    runsKey,
    saveError,
    schema,
    sourceColumns,
    sourceKind,
    sqlConnections.connections,
    sqlConnections.isLoading,
    task,
  ]);

  if (isLoading && !task) {
    return (
      <Container width="fluid">
        <div className="flex items-center justify-center py-24 text-muted-foreground">
          <LoaderCircleIcon className="size-6 animate-spin" />
        </div>
      </Container>
    );
  }

  if (notFound || !resourceConfig) {
    return (
      <Container width="fluid">
        <div className="flex flex-col items-center gap-3 py-24 text-center">
          <p className="text-sm font-medium">Task not found.</p>
          <Button variant="outline" size="sm" asChild>
            <Link href={acCompanyHref(companyId)}>Back to company</Link>
          </Button>
        </div>
      </Container>
    );
  }

  return (
    <Container width="fluid">
      <Form {...form}>
        <ResourceForm config={resourceConfig} />
      </Form>
      {/* AC-12-23 - the Mapping tab re-renders from the view the APPLY
          returned (`applyView`), never a second GET. */}
      {mappingReset.dialog}
    </Container>
  );
}
