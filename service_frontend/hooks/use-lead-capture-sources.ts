'use client';

/** The staff Leads pages' reads and actions (plan 64 L-C). */
import { useCallback, useEffect, useState } from 'react';
import { buildListNav } from '@/lib/list-context';
import { toast } from '@/lib/toast';
import { leadCaptureSourcesService } from '@/services/lead-capture-sources-service';

export interface UseLeadDetail {
  detail: import('@foundryx/lead-capture/types/lead-capture-sources').StaffLeadDetail | null;
  error: string | null;
  loading: boolean;
  redelivering: string | null;
  redeliver: (deliveryId: string) => Promise<void>;
  reload: () => void;
}

/** One lead with its delivery attempts (AC-64-53). */
export function useLeadDetail(id: string): UseLeadDetail {
  const [detail, setDetail] = useState<UseLeadDetail['detail']>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [redelivering, setRedelivering] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    leadCaptureSourcesService
      .leadDetail(id)
      .then((d) => live && setDetail(d))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : 'Could not load the lead.'))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [id, version]);

  const redeliver = useCallback(async (deliveryId: string) => {
    setRedelivering(deliveryId);
    try {
      await leadCaptureSourcesService.redeliver(deliveryId);
      toast.success('Sent again.');
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not send again.');
    } finally {
      setRedelivering(null);
      setVersion((v) => v + 1); // refused too: the lead may have changed since the page loaded
    }
  }, []);

  return { detail, error, loading, redelivering, redeliver, reload: () => setVersion((v) => v + 1) };
}

/** Prev/next on a lead page: re-runs the carried list query (and the
 * source filter the list was opened with) one row at a time. */
export function useLeadRecordNav(sourceId: string | null, hrefFor: (id: string, sourceId: string | null) => string) {
  const fetchAt = useCallback(
    async (query: import('@/types/resource').ListQuery, index: number) => {
      const res = await leadCaptureSourcesService.listLeads({ ...query, page: index, pageSize: 1 }, sourceId);
      return { recordId: res.data[0]?.id ?? null, total: res.total };
    },
    [sourceId],
  );
  const buildHref = useCallback(
    (recordId: string, ctx: string, index: number) => buildListNav(hrefFor(recordId, sourceId), { ctx, i: index }),
    [hrefFor, sourceId],
  );
  return { fetchAt, buildHref };
}
