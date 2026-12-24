'use client';

import { loadPlanner3dSettingsHistory } from '@/hooks/use-planner3d';
import { RecordHistory } from '@/components/platform/record-history';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

/** Who turned AI room pictures on or off, or changed their connection, and when. */
export function SettingsHistoryDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>History</DialogTitle>
        </DialogHeader>
        <DialogBody>
          {open && (
            <RecordHistory viewKey="planner3d.settings.history" load={loadPlanner3dSettingsHistory} />
          )}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
