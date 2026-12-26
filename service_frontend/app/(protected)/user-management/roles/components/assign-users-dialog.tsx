'use client';

import { useState } from 'react';
import type { AssignableUser } from '@/types/role';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { MultiSelect } from '@/components/platform/multi-select';

export interface AssignUsersDialogProps {
  assignable: AssignableUser[];
  onClose: () => void;
  /** Throws with the server's reason when the assignment is refused. */
  onAssign: (userIds: string[]) => Promise<void>;
}

/** Pick users and add them to the role. A refusal shows here and keeps the picks. */
export function AssignUsersDialog({
  assignable,
  onClose,
  onAssign,
}: AssignUsersDialogProps) {
  const [picked, setPicked] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    setSaving(true);
    setError(null);
    try {
      await onAssign(picked);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not assign.');
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Assign users</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-2">
          <MultiSelect
            options={assignable.map((u) => ({
              label: `${u.name ?? u.email} · ${u.email}`,
              value: u.id,
            }))}
            value={picked}
            onChange={setPicked}
            placeholder="Select users…"
            searchPlaceholder="Search users…"
            emptyText="No more users to assign."
            className="w-full"
          />
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="primary"
            onClick={submit}
            disabled={saving || !picked.length}
          >
            Assign
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
