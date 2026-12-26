'use client';

import { useCallback, useEffect, useState } from 'react';
import { useLeadCapture } from '../context';
import { leadCaptureErrorMessage } from '../lib/errors';
import type { DeliveredLeadCalls, LeadReceiverCalls } from '../types';
import type {
  LeadEvent,
  LeadField,
  LeadFieldList,
  LeadFormList,
  LeadFormQuestion,
  LeadFormQuestions,
  LeadReceiverCreated,
  LeadReceiverItem,
  LeadSourceItem,
} from '../types/lead-capture';

/**
 * Lead Capture hooks (lane L-D) - the screens' only way to the host's adapter
 * (screen -> hook -> adapter). Lists read through their ResourceList fetchers;
 * these cover the mutations + the non-list reads.
 */

export { leadCaptureErrorMessage };

const NO_RECEIVERS: LeadReceiverCalls = {
  list: async () => [],
  create: () => Promise.reject(new Error('The adapter has no receivers.')),
  sendTest: () => Promise.reject(new Error('The adapter has no receivers.')),
  remove: () => Promise.reject(new Error('The adapter has no receivers.')),
  pullUrl: '',
};

/** The adapter's receiver calls (`LeadDelivery` only). */
export function useReceiverCalls(): LeadReceiverCalls {
  return useLeadCapture().adapter.receivers ?? NO_RECEIVERS;
}

const NO_DELIVERED_LEADS: DeliveredLeadCalls = {
  list: async () => ({ data: [], total: 0 }),
  sendAgain: () => Promise.reject(new Error('The adapter has no delivered leads.')),
};

/** The adapter's delivered lead calls (`LeadDeliveries` only). */
export function useDeliveredLeadCalls(): DeliveredLeadCalls {
  return useLeadCapture().adapter.deliveredLeads ?? NO_DELIVERED_LEADS;
}

/** Run one async call with a busy flag. */
export function useBusy<A extends unknown[], R>(fn: (...args: A) => Promise<R>) {
  const [busy, setBusy] = useState(false);
  const run = useCallback(
    async (...args: A): Promise<R> => {
      setBusy(true);
      try {
        return await fn(...args);
      } finally {
        setBusy(false);
      }
    },
    [fn],
  );
  return { busy, run };
}

export function useCreateLeadReceiver(): {
  creating: boolean;
  create: (url: string, events: LeadEvent[]) => Promise<LeadReceiverCreated>;
} {
  const { busy, run } = useBusy(useReceiverCalls().create);
  return { creating: busy, create: run };
}

export function useSendTestPush(): (receiverId: string) => Promise<void> {
  return useReceiverCalls().sendTest;
}

export function useRemoveReceivers(): { removing: boolean; remove: (ids: string[]) => Promise<void> } {
  const { busy, run } = useBusy(useReceiverCalls().remove);
  return { removing: busy, remove: run };
}

/** Load state shared by the non-list reads. */
export interface LoadState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

export function useLoad<T>(load: () => Promise<T>, fallback: string): LoadState<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    load()
      .then((value) => {
        if (alive) setData(value);
      })
      .catch((err: unknown) => {
        if (alive) setError(leadCaptureErrorMessage(err, fallback));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [load, fallback, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data, loading, error, reload };
}

/** The receivers as one list (the Delivery page's Push / Pull only state). */
export function useReceivers(): LoadState<LeadReceiverItem[]> {
  const { words } = useLeadCapture();
  return useLoad(useReceiverCalls().list, words.receiversLoadFailed);
}

export function useLeadFields(): LoadState<LeadFieldList> & {
  saving: boolean;
  save: (fields: LeadField[]) => Promise<LeadFieldList>;
} {
  const { adapter, words } = useLeadCapture();
  const state = useLoad(adapter.getFields, words.fieldsLoadFailed);
  const { busy, run } = useBusy(adapter.saveFields);
  return { ...state, saving: busy, save: run };
}

export function useLeadSources(): LoadState<LeadSourceItem[]> {
  const { adapter, words } = useLeadCapture();
  return useLoad(adapter.allSources, words.sourcesLoadFailed);
}

/** `fromMeta: false` (the "All forms" map) skips the Meta read: there is no
 *  single form to read, and the call would only answer `invalid_form_id`. */
export function useFormQuestions(
  sourceId: string,
  formId: string,
  fromMeta = true,
): LoadState<LeadFormQuestions> {
  const { adapter, words } = useLeadCapture();
  const load = useCallback(
    () =>
      fromMeta
        ? adapter.formQuestions(sourceId, formId)
        : Promise.resolve<LeadFormQuestions>({ formId, formName: null, data: [] }),
    [adapter, sourceId, formId, fromMeta],
  );
  return useLoad(load, words.questionsLoadFailed);
}

export function useSaveFieldMap(): {
  saving: boolean;
  save: (sourceId: string, formId: string, map: Record<string, string | null>) => Promise<LeadSourceItem>;
} {
  const { busy, run } = useBusy(useLeadCapture().adapter.saveFieldMap);
  return { saving: busy, save: run };
}

/** The Page's Instant Forms (Add form picker). Empty `sourceId` = nothing to load. */
export function useSourceForms(sourceId: string): LoadState<LeadFormList> {
  const { adapter, words } = useLeadCapture();
  const load = useCallback(
    () =>
      sourceId
        ? adapter.listForms(sourceId)
        : Promise.resolve<LeadFormList>({ formsMode: 'all', formIds: [], tosAccepted: null, data: [] }),
    [adapter, sourceId],
  );
  return useLoad(load, words.formsLoadFailed);
}

/** At most this many forms are read for the "All forms" popup. */
const ALL_FORMS_READ_CAP = 25;

/**
 * Every Instant Form's questions for one Page (the "All forms" popup). Never
 * fails: a form (or the whole form list) Meta will not answer is skipped, and
 * the popup falls back to the stored lines. `enabled: false` loads nothing.
 */
export function useAllFormsQuestions(sourceId: string, enabled: boolean): LoadState<LeadFormQuestion[][]> {
  const { adapter, words } = useLeadCapture();
  const load = useCallback(async (): Promise<LeadFormQuestion[][]> => {
    if (!enabled || !sourceId) return [];
    let forms: LeadFormList['data'] = [];
    try {
      forms = (await adapter.listForms(sourceId)).data;
    } catch {
      return [];
    }
    const read = await Promise.allSettled(
      forms.slice(0, ALL_FORMS_READ_CAP).map((f) => adapter.formQuestions(sourceId, f.id)),
    );
    return read.flatMap((r) => (r.status === 'fulfilled' ? [r.value.data] : []));
  }, [adapter, sourceId, enabled]);
  return useLoad(load, words.questionsLoadFailed);
}
