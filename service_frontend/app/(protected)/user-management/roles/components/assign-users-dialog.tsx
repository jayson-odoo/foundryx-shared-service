'use client';

import { useCallback, useEffect, useState } from 'react';
import { MultiSelect } from '@/components/platform/multi-select';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { roleService } from '@/services/role-service';
import type { AssignableUser } from '@/types/role';

export interface AssignUsersDialogProps {
  roleId: string;
  onClose: () => void;
  /** Throws with the server's reason when the assignment is refused. */
  onAssign: (users: AssignableUser[]) => Promise<void>;
}

/** Pick users and add them to the role. A refusal shows here and keeps the
 *  picks, so the popup cannot be closed while the server is still answering. */
export function AssignUsersDialog({ roleId, onClose, onAssign }: AssignUsersDialogProps) {
  const [assignable, setAssignable] = useState<AssignableUser[] | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setAssignable(await roleService.listAssignable(roleId));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load users.');
    }
  }, [roleId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function submit() {
    if (!assignable) return;
    setSaving(true);
    setError(null);
    try {
      await onAssign(assignable.filter((u) => picked.includes(u.id)));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not assign.');
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !saving && onClose()}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Assign users</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-2">
          <MultiSelect
            options={(assignable ?? []).map((u) => ({
              label: `${u.name ?? u.email} · ${u.email}`,
              value: u.id,
            }))}
            value={picked}
            onChange={setPicked}
            placeholder="Select users…"
            searchPlaceholder="Search users…"
            emptyText="No more users to assign."
            disabled={!assignable}
            className="w-full"
          />
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {error && !assignable && (
            <Button variant="outline" size="sm" onClick={load}>
              Try again
            </Button>
          )}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button variant="primary" onClick={submit} disabled={saving || !picked.length}>
            Assign
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
