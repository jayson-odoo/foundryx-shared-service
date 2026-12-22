'use client';

import { useEffect, useRef, useState } from 'react';
import { AlertCircle, Loader2, TriangleAlert } from 'lucide-react';
import { toast } from '@/lib/toast';
import { Alert, AlertIcon, AlertTitle, AlertToolbar } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardHeading, CardTitle, CardToolbar } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { deferredToast, dismissDeferredToast } from '@/components/platform/resource-actions/deferred-toast';
import { useDeferredAction } from '@/hooks/use-deferred-action';
import { leadCaptureErrorMessage, useLeadCleanUp } from '@/hooks/use-lead-capture';
import { LEAD_CLEAN_UP_MAX_DAYS, LEAD_CLEAN_UP_MIN_DAYS } from '@/types/lead-capture';

export interface CleanUpCardProps {
  canManage: boolean;
}

const leads = (n: number) => `${n} ${n === 1 ? 'lead' : 'leads'}`;

/**
 * The company's own rule for deleting old lead data: off until someone turns
 * it on. Leads that were never delivered are kept, with a warning, until a
 * person deletes them (`lead_capture_clean_up.delete_undelivered`).
 */
export function CleanUpCard({ canManage }: CleanUpCardProps) {
  const { data, loading, error, reload, saving, save } = useLeadCleanUp();
  const [enabled, setEnabled] = useState(false);
  const [days, setDays] = useState('');
  const [submitted, setSubmitted] = useState(false);
  const daysRef = useRef<HTMLInputElement>(null);
  const toastIdRef = useRef<string | number | null>(null);

  useEffect(() => {
    if (!data) return;
    setEnabled(data.enabled);
    setDays(String(data.days));
  }, [data]);

  const settle = () => {
    if (toastIdRef.current !== null) dismissDeferredToast(toastIdRef.current);
    toastIdRef.current = null;
  };
  const removal = useDeferredAction({
    onCommitted: () => {
      settle();
      toast.success('Undelivered leads deleted.');
      reload();
    },
    onFailed: (message) => {
      settle();
      toast.error(message || 'Could not delete the leads.');
      reload();
    },
    onCancelledElsewhere: settle,
  });

  const startRemoval = async () => {
    if (!data) return;
    try {
      const { commitAt, windowSeconds } = await removal.start(
        'lead_capture_clean_up.delete_undelivered',
        { entityType: 'lead_capture_clean_up', entityId: 'undelivered' },
        { countedAt: data.countedAt, days: data.days },
      );
      toastIdRef.current = deferredToast({
        id: 'pending-action-lead-capture-clean-up',
        verb: 'Deleting undelivered leads',
        commitAt,
        windowSeconds,
        onCancel: () => {
          void removal.cancel();
          settle();
        },
      });
    } catch (err) {
      toast.error(leadCaptureErrorMessage(err, 'Could not delete the leads.'));
    }
  };

  const count = Number(days);
  const daysError =
    /^\d+$/.test(days.trim()) && count >= LEAD_CLEAN_UP_MIN_DAYS && count <= LEAD_CLEAN_UP_MAX_DAYS
      ? null
      : `Enter ${LEAD_CLEAN_UP_MIN_DAYS} to ${LEAD_CLEAN_UP_MAX_DAYS} days.`;
  const dirty = data ? enabled !== data.enabled || days.trim() !== String(data.days) : false;

  const onSave = async () => {
    setSubmitted(true);
    if (daysError) {
      daysRef.current?.focus();
      return;
    }
    try {
      await save(enabled, count);
      toast.success('Lead data setting saved.');
      setSubmitted(false);
      reload();
    } catch (err) {
      toast.error(leadCaptureErrorMessage(err, 'Could not save the setting. Please try again.'));
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardHeading>
          <CardTitle>Old lead data</CardTitle>
        </CardHeading>
        {canManage && data && (
          <CardToolbar>
            <Button variant="outline" size="sm" disabled={saving || !dirty} onClick={() => void onSave()}>
              {saving && <Loader2 className="size-4 animate-spin" />}
              Save setting
            </Button>
          </CardToolbar>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {loading && !data && <Loader2 className="size-5 animate-spin text-muted-foreground" />}
        {error && !data && (
          <Alert variant="destructive">
            <AlertIcon>
              <AlertCircle />
            </AlertIcon>
            <AlertTitle>{error}</AlertTitle>
            <AlertToolbar>
              <Button variant="outline" size="sm" onClick={reload}>
                Try again
              </Button>
            </AlertToolbar>
          </Alert>
        )}
        {data && (
          <>
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:gap-10">
              <div className="flex flex-col gap-2">
                <Label htmlFor="lead-clean-up-enabled">Delete answers, email and phone</Label>
                <Switch
                  id="lead-clean-up-enabled"
                  checked={enabled}
                  disabled={!canManage || saving}
                  onCheckedChange={setEnabled}
                />
              </div>
              <div className="flex flex-col gap-2">
                <Label htmlFor="lead-clean-up-days">Days after the lead arrived</Label>
                <Input
                  ref={daysRef}
                  id="lead-clean-up-days"
                  inputMode="numeric"
                  className="w-32"
                  value={days}
                  maxLength={4}
                  disabled={!canManage || saving}
                  aria-invalid={submitted && daysError ? true : undefined}
                  aria-describedby={submitted && daysError ? 'lead-clean-up-days-error' : undefined}
                  onChange={(e) => setDays(e.target.value)}
                />
                {submitted && daysError && (
                  <p id="lead-clean-up-days-error" className="text-xs text-destructive">
                    {daysError}
                  </p>
                )}
              </div>
            </div>
            {data.enabled && data.due > 0 && (
              <p className="text-sm">{leads(data.due)} will be deleted in the next daily run.</p>
            )}
            {data.enabled && data.undelivered > 0 && (
              <Alert variant="warning" appearance="light">
                <AlertIcon>
                  <TriangleAlert />
                </AlertIcon>
                <AlertTitle>{`${data.undelivered} undelivered ${data.undelivered === 1 ? 'lead' : 'leads'} kept`}</AlertTitle>
                {canManage && (
                  <AlertToolbar>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={removal.state.status === 'pending' || removal.state.status === 'committing'}
                      onClick={() => void startRemoval()}
                    >
                      Delete
                    </Button>
                  </AlertToolbar>
                )}
              </Alert>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
