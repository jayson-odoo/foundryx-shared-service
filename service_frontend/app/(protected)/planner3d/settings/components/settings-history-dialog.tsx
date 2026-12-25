'use client';

import { loadPlanner3dSettingsHistory } from '@/hooks/use-planner3d';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { RecordHistory } from '@/components/platform/record-history';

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
      <DialogContent
        className="max-w-6xl max-sm:h-dvh max-sm:max-h-dvh max-sm:max-w-none max-sm:rounded-none max-sm:pb-[env(safe-area-inset-bottom)]"
        aria-describedby={undefined}
      >
        <DialogHeader>
          <DialogTitle>History</DialogTitle>
        </DialogHeader>
        <DialogBody>
          {open && (
            <RecordHistory
              viewKey="planner3d.settings.history"
              load={loadPlanner3dSettingsHistory}
            />
          )}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
