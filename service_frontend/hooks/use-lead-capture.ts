'use client';

import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '@/lib/api-client';
import { leadCaptureService } from '@/services/lead-capture-service';
import type {
  LeadCleanUp,
  LeadEvent,
  LeadField,
  LeadFieldList,
  LeadFormList,
  LeadFormQuestion,
  LeadFormQuestions,
  LeadKeyCreated,
  LeadKeyScope,
  LeadReceiverCreated,
  LeadReceiverItem,
  LeadSourceItem,
} from '@/types/lead-capture';

/**
 * Lead Capture hooks (lane L-D) - the screens' only way to the service layer
 * (UI -> hook -> service -> api-client). Lists read through their ResourceList
 * fetchers; these cover the mutations + the non-list reads.
 */

/** Plain message for a failed call: the backend's `{code, message}` detail, else the error text. */
export function leadCaptureErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const detail = err.detail as { message?: unknown } | undefined;
    if (detail && typeof detail.message === 'string' && detail.message) return detail.message;
    if (err.message) return err.message;
  }
  return fallback;
}

/** Run one async call with a busy flag. */
function useBusy<A extends unknown[], R>(fn: (...args: A) => Promise<R>) {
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

export function useCreateLeadKey(): {
  creating: boolean;
  create: (name: string, scope: LeadKeyScope) => Promise<LeadKeyCreated>;
} {
  const { busy, run } = useBusy(leadCaptureService.createKey);
  return { creating: busy, create: run };
}

export function useCreateLeadReceiver(): {
  creating: boolean;
  create: (url: string, events: LeadEvent[]) => Promise<LeadReceiverCreated>;
} {
  const { busy, run } = useBusy(leadCaptureService.createReceiver);
  return { creating: busy, create: run };
}

export function useSendTestPush(): (receiverId: string) => Promise<void> {
  return leadCaptureService.sendTestPush;
}

export function useRemoveReceivers(): { removing: boolean; remove: (ids: string[]) => Promise<void> } {
  const { busy, run } = useBusy(leadCaptureService.removeReceivers);
  return { removing: busy, remove: run };
}

/** Load state shared by the non-list reads. */
export interface LoadState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

function useLoad<T>(load: () => Promise<T>, fallback: string): LoadState<T> {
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
  return useLoad(leadCaptureService.listReceivers, 'Could not load the receivers.');
}

export function useLeadFields(): LoadState<LeadFieldList> & {
  saving: boolean;
  save: (fields: LeadField[]) => Promise<LeadFieldList>;
} {
  const state = useLoad(leadCaptureService.getFields, 'Could not load the lead fields.');
  const { busy, run } = useBusy(leadCaptureService.saveFields);
  return { ...state, saving: busy, save: run };
}

export function useLeadCleanUp(): LoadState<LeadCleanUp> & {
  saving: boolean;
  save: (enabled: boolean, days: number) => Promise<LeadCleanUp>;
} {
  const state = useLoad(leadCaptureService.getCleanUp, 'Could not load the lead data setting.');
  const { busy, run } = useBusy(leadCaptureService.saveCleanUp);
  return { ...state, saving: busy, save: run };
}

export function useLeadSources(): LoadState<LeadSourceItem[]> {
  return useLoad(leadCaptureService.listSources, 'Could not load the lead sources.');
}

/** `fromMeta: false` (the "All forms" map) skips the Meta read: there is no
 *  single form to read, and the call would only answer `invalid_form_id`. */
export function useFormQuestions(
  sourceId: string,
  formId: string,
  fromMeta = true,
): LoadState<LeadFormQuestions> {
  const load = useCallback(
    () =>
      fromMeta
        ? leadCaptureService.formQuestions(sourceId, formId)
        : Promise.resolve<LeadFormQuestions>({ formId, formName: null, data: [] }),
    [sourceId, formId, fromMeta],
  );
  return useLoad(load, 'Could not load the form questions.');
}

export function useSaveFieldMap(): {
  saving: boolean;
  save: (sourceId: string, formId: string, map: Record<string, string | null>) => Promise<LeadSourceItem>;
} {
  const { busy, run } = useBusy(leadCaptureService.saveFieldMap);
  return { saving: busy, save: run };
}

/** The Page's Instant Forms (Add form picker). Empty `sourceId` = nothing to load. */
export function useSourceForms(sourceId: string): LoadState<LeadFormList> {
  const load = useCallback(
    () =>
      sourceId
        ? leadCaptureService.listForms(sourceId)
        : Promise.resolve<LeadFormList>({ formsMode: 'all', formIds: [], tosAccepted: null, data: [] }),
    [sourceId],
  );
  return useLoad(load, "Could not load the Page's forms.");
}

/** At most this many forms are read for the "All forms" popup. */
const ALL_FORMS_READ_CAP = 25;

/**
 * Every Instant Form's questions for one Page (the "All forms" popup). Never
 * fails: a form (or the whole form list) Meta will not answer is skipped, and
 * the popup falls back to the stored lines. `enabled: false` loads nothing.
 */
export function useAllFormsQuestions(sourceId: string, enabled: boolean): LoadState<LeadFormQuestion[][]> {
  const load = useCallback(async (): Promise<LeadFormQuestion[][]> => {
    if (!enabled || !sourceId) return [];
    let forms: LeadFormList['data'] = [];
    try {
      forms = (await leadCaptureService.listForms(sourceId)).data;
    } catch {
      return [];
    }
    const read = await Promise.allSettled(
      forms.slice(0, ALL_FORMS_READ_CAP).map((f) => leadCaptureService.formQuestions(sourceId, f.id)),
    );
    return read.flatMap((r) => (r.status === 'fulfilled' ? [r.value.data] : []));
  }, [sourceId, enabled]);
  return useLoad(load, 'Could not load the form questions.');
}
