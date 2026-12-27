'use client';

import type { RoleUser } from '@/types/role';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

export interface AssignedUserTextDialogProps {
  user: RoleUser;
  onClose: () => void;
}

/** A row's name and email uncut, for a screen without a mouse to hover with. */
export function AssignedUserTextDialog({
  user,
  onClose,
}: AssignedUserTextDialogProps) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Full text</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-2 break-words text-sm">
          <p className="font-medium">{user.name ?? '-'}</p>
          <p className="text-muted-foreground">{user.email}</p>
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
