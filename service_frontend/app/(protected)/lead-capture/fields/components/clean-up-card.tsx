'use client';

import { useEffect, useRef, useState } from 'react';
import { AlertCircle, EllipsisVertical, Loader2 } from 'lucide-react';
import { toast } from '@/lib/toast';
import { Alert, AlertIcon, AlertTitle, AlertToolbar } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardHeading, CardTitle, CardToolbar } from '@/components/ui/card';
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { ChangeHint } from '@/components/platform/change-hint';
import { RecordHistory } from '@/components/platform/record-history';
import { ScheduledTasksDialog } from '@/components/platform/scheduled-tasks';
import { leadCaptureErrorMessage } from '@foundryx/lead-capture/lib/errors';
import { useLeadCleanUp } from '@/hooks/use-lead-clean-up';
import { LEAD_CLEAN_UP_MAX_DAYS, LEAD_CLEAN_UP_MIN_DAYS } from '@/types/lead-clean-up';

export interface CleanUpCardProps {
  canManage: boolean;
}

const leads = (n: number) => `${n} ${n === 1 ? 'lead' : 'leads'}`;

/**
 * The company's own rule for deleting old lead data: off until someone turns
 * it on. Leads that were never delivered are counted here and never deleted.
 */
export function CleanUpCard({ canManage }: CleanUpCardProps) {
  const { data, loading, error, reload, saving, save, loadHistory, tasks } = useLeadCleanUp();
  const [enabled, setEnabled] = useState(false);
  const [days, setDays] = useState('');
  const [submitted, setSubmitted] = useState(false);
  const daysRef = useRef<HTMLInputElement>(null);

  const [open, setOpen] = useState<'history' | 'tasks' | null>(null);

  useEffect(() => {
    if (!data) return;
    setEnabled(data.enabled);
    setDays(String(data.days));
  }, [data]);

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
        {data && (
          <CardToolbar>
            {canManage && (
              <Button variant="outline" disabled={saving || !dirty} onClick={() => void onSave()}>
                {saving && <Loader2 className="size-4 animate-spin" />}
                Save setting
              </Button>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" mode="icon" aria-label="More">
                  <EllipsisVertical />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => setOpen('history')}>History</DropdownMenuItem>
                {/* A run uses the saved setting: never over days that are only typed. */}
                <DropdownMenuItem disabled={dirty} onSelect={() => setOpen('tasks')}>
                  Scheduled tasks
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </CardToolbar>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <ChangeHint id="lead-clean-up">New: have old lead data deleted after the days you set.</ChangeHint>
        {loading && !data && <Loader2 className="size-5 animate-spin text-muted-foreground" />}
        {error && !data && (
          <Alert variant="destructive">
            <AlertIcon>
              <AlertCircle />
            </AlertIcon>
            <AlertTitle>{error}</AlertTitle>
            <AlertToolbar>
              <Button variant="outline" onClick={reload}>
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
              <p className="text-sm">{`${data.undelivered} undelivered ${data.undelivered === 1 ? 'lead' : 'leads'} kept.`}</p>
            )}
          </>
        )}
      </CardContent>
      <Dialog open={open === 'history'} onOpenChange={() => setOpen(null)}>
        <DialogContent className="max-w-6xl" aria-describedby={undefined}>
          <DialogHeader>
            <DialogTitle>Old lead data history</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <RecordHistory viewKey="lead-capture.clean-up.history" load={loadHistory} />
          </DialogBody>
        </DialogContent>
      </Dialog>
      <ScheduledTasksDialog open={open === 'tasks'} onOpenChange={() => setOpen(null)} source={tasks} />
    </Card>
  );
}
