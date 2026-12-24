'use client';

import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import type { Planner3dJobRow } from '@/types/planner3d';
import { errorText } from './job-format';

/** A job's whole error, from the list's View full text. */
export function JobErrorDialog({ job, onClose }: { job: Planner3dJobRow | null; onClose: () => void }) {
  return (
    <Dialog open={job !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Error</DialogTitle>
        </DialogHeader>
        <DialogBody className="max-h-[60vh] overflow-y-auto">
          <p className="whitespace-pre-wrap break-words text-sm">{errorText(job?.error ?? null)}</p>
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
