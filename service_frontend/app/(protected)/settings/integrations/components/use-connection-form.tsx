'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { zodResolver } from '@hookform/resolvers/zod';
import { get, set, useForm, type UseFormReturn } from 'react-hook-form';
import { CircleCheck, HardDriveDownload, History, ListX, Plug, PlugZap, Unplug } from 'lucide-react';
import { refusedFields } from '@/lib/api-client';
import { RECORD_ERROR_TOAST } from '@/lib/record-error-toast';
import { toast } from '@/lib/toast';
import { useFx } from '@/hooks/use-fx';
import { useFxActor } from '@/components/fx/pages/w4-templates/use-fx-actor';
import { PagedRecordHistory } from '@/components/platform/record-history';
import type { ResourceFormConfig } from '@/components/platform/resource-form';
import type { ListQuery } from '@/types/resource';
import { integrationService } from '@/services/integration-service';
import type { Connection, IntegrationProvider } from '@/types/integration';
import { ConfigurationTab, HealthCard, type RefusedField } from './connection-form-fields';
import { connectionHistoryPage, HISTORY_ACTIONS } from './connection-history';
import { NotListedServers } from './not-listed-servers';
import { useConnectionActions } from './use-connection-actions';
import { connectionFormHref, connectionFormPath, integrationsListPath } from './paths';
import {
  connectionFormSchema,
  defaultsForProvider,
  isFieldVisible,
  requiredFieldErrors,
  toConnectionInput,
  valuesForConnection,
  type ConnectionFormValues,
} from './connection-schema';

const FX_FORM_ICONS = {
  test: <PlugZap aria-hidden="true" className="size-[18px]" />,
  'set-active': <CircleCheck aria-hidden="true" className="size-[18px]" />,
  'migrate-storage': <HardDriveDownload aria-hidden="true" className="size-[18px]" />,
  disconnect: <Unplug aria-hidden="true" className="size-[18px]" />,
};

/** Platform-only records: new, so no frozen old look holds them back. */
const PLATFORM_ONLY_TYPES = ['google_forms', 'autocount_servers'];

const BLANK: ConnectionFormValues = { provider: '', name: '', config: {}, credentials: {} };

export interface UseConnectionFormResult {
  config: ResourceFormConfig<Connection> | null;
  form: UseFormReturn<ConnectionFormValues>;
  isLoading: boolean;
  notFound: boolean;
}

/** Loads the record + catalog, wires RHF, and assembles the form config. */
export function useConnectionForm(
  connectionId: string | undefined,
  initialEditing: boolean,
  initialProvider?: string,
): UseConnectionFormResult {
  const router = useRouter();
  const actions = useConnectionActions();
  const creating = !connectionId;
  const fx = useFx();
  const byWhom = useFxActor();

  const [connection, setConnection] = useState<Connection | null>(null);
  const [providers, setProviders] = useState<IntegrationProvider[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);

  const form = useForm<ConnectionFormValues>({
    mode: 'onTouched',
    resolver: async (values, context, options) => {
      const checked = await zodResolver(connectionFormSchema)(values, context, options);
      if (refused.current.size === 0) return checked;
      const errors = { ...checked.errors };
      for (const [name, message] of Array.from(refused.current)) {
        if (!get(errors, name)) set(errors, name, { type: 'server', message });
      }
      return { values: {}, errors };
    },
    defaultValues: BLANK,
  });

  // What the server refused, until that field changes: a blur re-checks the
  // form, and the form's own rules know nothing of it.
  const refused = useRef(new Map<string, string>());
  const [refusedField, setRefusedField] = useState<RefusedField | null>(null);

  // The server the "Not on the list" tab just added.
  const justAllowed = useRef<string | null>(null);

  // The picked provider drives the dynamic field schema.
  const providerKey = form.watch('provider');
  const provider = useMemo(
    () => providers.find((p) => p.provider === providerKey) ?? null,
    [providers, providerKey],
  );

  // Load the catalog once.
  useEffect(() => {
    integrationService.providers().then(setProviders).catch(() => setProviders([]));
  }, []);

  // Load the record (or start blank for create).
  useEffect(() => {
    let active = true;
    if (creating) {
      setConnection(null);
      form.reset(BLANK);
      setIsLoading(false);
      return;
    }
    setIsLoading(true);
    integrationService
      .get(connectionId)
      .then((c) => {
        if (!active) return;
        setConnection(c);
        setNotFound(false);
      })
      .catch(() => active && setNotFound(true))
      .finally(() => active && setIsLoading(false));
    return () => {
      active = false;
    };
  }, [connectionId, creating, form]);

  // Create with a provider already chosen (a module's settings page deep-links
  // straight to its own connection kind, so the operator is never offered a
  // provider that is wrong for the page they came from). Runs once, and only
  // while the picker is still untouched.
  useEffect(() => {
    if (!creating || !initialProvider) return;
    if (form.getValues('provider')) return;
    const p = providers.find((x) => x.provider === initialProvider);
    if (p) form.reset(defaultsForProvider(p));
  }, [creating, initialProvider, providers, form]);

  // Prefill once BOTH the record and its provider schema are known.
  useEffect(() => {
    if (!connection) return;
    const p = providers.find((x) => x.provider === connection.provider);
    if (!p) return;
    const allowed = justAllowed.current;
    justAllowed.current = null;
    const next = valuesForConnection(p, connection);
    refused.current.clear();
    if (allowed === null) {
      form.reset(next);
      return;
    }
    // Allow was pressed in the middle of an edit: keep what was typed.
    const keep = (['name', 'config.hosts', 'config.refuse'] as const)
      .filter((field) => form.getFieldState(field).isDirty)
      .map((field) => ({ field, typed: form.getValues(field) }));
    form.reset(next);
    for (const { field, typed } of keep) {
      const value = field === 'config.hosts' ? `${typed.trimEnd()}\n${allowed}`.trim() : typed;
      form.setValue(field, value, { shouldDirty: true });
    }
  }, [connection, providers, form]);

  // The message goes once its field changes.
  useEffect(() => {
    const subscription = form.watch((_, { name }) => {
      if (name && refused.current.delete(name)) form.clearErrors(name);
    });
    return () => subscription.unsubscribe();
  }, [form]);

  const onProviderChange = (key: string) => {
    const p = providers.find((x) => x.provider === key);
    if (!p) return;
    refused.current.clear();
    // Re-seed the whole form - field sets differ per provider.
    form.reset(defaultsForProvider(p));
  };

  /** Says each problem beside its field and takes the person to the first one. */
  const showFieldErrors = (
    errors: { path: RefusedField['name']; message: string }[],
    setActiveTab?: (id: string) => void,
  ) => {
    for (const e of errors) form.setError(e.path, { message: e.message });
    setActiveTab?.('configuration');
    setRefusedField({ name: errors[0].path });
  };

  /** A refusal about a field this form shows; anything else stays a message on top. */
  const isShown = (path: string): path is RefusedField['name'] => {
    if (path === 'provider') return creating;
    if (path === 'name') return true;
    const [group, key] = path.split('.');
    const field = provider?.fields.find((f) => f.key === key);
    return (
      !!field &&
      group === (field.secret ? 'credentials' : 'config') &&
      isFieldVisible(field, form.getValues('config'))
    );
  };

  const onSave = async (ctx?: { setActiveTab: (id: string) => void }): Promise<boolean> => {
    refused.current.clear();
    const valid = await form.trigger();
    if (!valid) {
      const missing = (['provider', 'name'] as const).flatMap((path) => {
        const message = form.getFieldState(path).error?.message;
        return message ? [{ path, message }] : [];
      });
      if (missing.length) showFieldErrors(missing, ctx?.setActiveTab);
      return false;
    }
    const values = form.getValues();
    if (!provider) {
      form.setError('provider', { message: 'Pick a provider.' });
      return false;
    }
    // Per-provider required checks (dynamic fields sit outside the zod base).
    const errors = requiredFieldErrors(provider, values, creating, connection?.savedSecrets);
    if (errors.length) {
      showFieldErrors(errors, ctx?.setActiveTab);
      return false;
    }
    try {
      const input = toConnectionInput(values, provider);
      if (creating) {
        const created = await integrationService.create(input);
        toast.dismiss(RECORD_ERROR_TOAST.id);
        // Foundryx UIUX switch only: the done toast names what and who.
        if (fx) toast.fxDone({ what: `${created.name} connected`, byWhom });
        else toast.success(`${created.name} connected - run a test to verify it.`);
        router.push(connectionFormPath(created.id));
        return true;
      }
      const updated = await integrationService.update(connection!.id, input);
      toast.dismiss(RECORD_ERROR_TOAST.id);
      setConnection(updated);
      form.reset(valuesForConnection(provider, updated));
      if (fx) toast.fxDone({ what: `${updated.name} saved`, byWhom });
      else toast.success('Connection saved.');
      return true;
    } catch (e) {
      const fields = refusedFields(e).flatMap(([path, message]) => (isShown(path) ? [{ path, message }] : []));
      if (fields.length) {
        toast.dismiss(RECORD_ERROR_TOAST.id); // this refusal replaces an older one
        for (const { path, message } of fields) refused.current.set(path, message);
        showFieldErrors(fields, ctx?.setActiveTab);
      } else {
        toast.error(e instanceof Error ? e.message : 'Save failed.', RECORD_ERROR_TOAST);
      }
      return false;
    }
  };

  // Stable across renders (fix round 2, AC-DLA-30/31 D7) - see use-user-form.tsx.
  const fetchRecordAt = useCallback(
    (query: ListQuery, index: number) =>
      integrationService.getAt(query, index).then((r) => ({
        recordId: r.connection?.id ?? null,
        total: r.total,
      })),
    [],
  );
  const recordId = connection?.id;
  const loadHistory = useCallback(
    (query: ListQuery) => connectionHistoryPage(recordId!, query),
    [recordId],
  );
  // Re-pull the record: a test flips its status, Allow adds to its list.
  const reloadConnection = useCallback(() => {
    if (!recordId) return;
    integrationService
      .get(recordId)
      .then(setConnection)
      .catch(() => {
        justAllowed.current = null;
      });
  }, [recordId]);
  const onServerAllowed = useCallback(
    (server: string) => {
      justAllowed.current = server;
      reloadConnection();
    },
    [reloadConnection],
  );
  const buildRecordHref = useCallback(
    (recordId: string, ctx: string, index: number) => connectionFormHref(recordId, { ctx, index }),
    [],
  );

  // Read outside the memo and listed in its deps: read inside, the config
  // kept the first value and the discard guard never saw typed changes.
  const formDirty = form.formState.isDirty;
  const config = useMemo<ResourceFormConfig<Connection> | null>(() => {
    if (isLoading || notFound) return null;

    return {
      breadcrumb: [
        { label: 'Home', href: '/' },
        { label: 'Settings' },
        { label: 'Integrations', href: integrationsListPath },
        { label: creating ? 'New integration' : (connection?.name ?? 'Connection') },
      ],
      backHref: integrationsListPath,
      backLabel: 'Back to integrations',
      title: creating ? 'Connect integration' : (connection?.name ?? 'Connection'),
      subtitle: creating
        ? 'Connect an external service to this workspace'
        : (provider?.title ?? connection?.provider),
      tabs: [
        {
          id: 'configuration',
          label: 'Configuration',
          icon: Plug,
          render: ({ editing }) => (
            <>
              <ConfigurationTab
                form={form}
                editing={editing}
                creating={creating}
                providers={providers}
                provider={provider}
                onProviderChange={onProviderChange}
                connection={connection}
                refusedField={refusedField}
              />
              {!creating && connection && (
                <HealthCard
                  connection={connection}
                  provider={provider}
                  canManage
                  onChanged={(c) => c && setConnection(c)}
                />
              )}
            </>
          ),
        },
        ...(connection?.type === 'autocount_servers'
          ? [
              {
                id: 'not-listed',
                label: 'Not on the list',
                icon: ListX,
                render: () => <NotListedServers key={connection.updatedAt} onAllowed={onServerAllowed} />,
              },
            ]
          : []),
        // The old look is frozen by its parity snapshots, so there only a
        // platform-only record, which it never had, shows its History.
        ...(connection && (fx || PLATFORM_ONLY_TYPES.includes(connection.type))
          ? [
              {
                id: 'history',
                label: 'History',
                icon: History,
                render: () => (
                  <PagedRecordHistory
                    key={`${connection.id}:${connection.updatedAt}`}
                    viewKey="integrations.connection.history"
                    fetchPage={loadHistory}
                    actions={HISTORY_ACTIONS}
                  />
                ),
              },
            ]
          : []),
      ],
      actions,
      actionRows: connection ? [connection] : [],
      // Form-surface Test flips status/lastTestedAt - re-pull the record so
      // the Health card reflects it without a page refresh.
      onReload: reloadConnection,
      editable: !creating,
      editPermission: 'integrations.manage',
      initialEditing: creating ? true : initialEditing,
      isDirty: formDirty,
      onSave,
      onCancel: () => {
        if (creating) {
          router.push(integrationsListPath);
          return;
        }
        refused.current.clear();
        if (connection && provider) form.reset(valuesForConnection(provider, connection));
      },
      recordNav: creating
        ? undefined
        : { fetchAt: fetchRecordAt, buildHref: buildRecordHref },
      // Foundryx UIUX switch only (ignored with it off): Save / Edit is the
      // red action; Test connection, Set as active, Migrate storage and
      // Disconnect are icon actions.
      fx: {
        mainActionId: 'save',
        discardName: creating ? undefined : connection?.name,
        iconFor: FX_FORM_ICONS,
      },
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    fx,
    byWhom,
    formDirty,
    isLoading,
    notFound,
    creating,
    connection,
    providers,
    provider,
    refusedField,
    actions,
    form,
    initialEditing,
    router,
    fetchRecordAt,
    buildRecordHref,
    loadHistory,
    reloadConnection,
    onServerAllowed,
  ]);

  return { config, form, isLoading, notFound };
}
