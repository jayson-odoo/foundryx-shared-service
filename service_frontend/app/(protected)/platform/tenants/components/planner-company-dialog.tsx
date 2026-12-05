'use client';

import { useState } from 'react';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import type { Planner3dCompany } from '@/types/planner3d-companies';

/** Mirrors the backend CODE_RE (company_service.py): 1 to 32 letters, digits, - or _. */
const CODE_RE = /^[A-Za-z0-9_-]{1,32}$/;

export interface PlannerCompanyDialogValues {
  code: string;
  displayName: string | null;
  active: boolean;
}

export interface PlannerCompanyDialogProps {
  /** The company being changed; absent = register a new code. */
  company?: Planner3dCompany;
  onClose: () => void;
  /** Throws with the backend's refusal message when the save is refused. */
  onSave: (values: PlannerCompanyDialogValues) => Promise<void>;
}

/** Register a company code, or change a registered one's display name and active
 *  flag (the code itself is fixed once registered - contract 7.1). */
export function PlannerCompanyDialog({ company, onClose, onSave }: PlannerCompanyDialogProps) {
  const editing = Boolean(company);
  const [code, setCode] = useState(company?.code ?? '');
  const [displayName, setDisplayName] = useState(company?.displayName ?? '');
  const [active, setActive] = useState(company?.active ?? true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A registered code is fixed, so only a new one is checked.
  const valid = editing || CODE_RE.test(code.trim());

  const handleSave = async () => {
    if (!valid) return;
    setSaving(true);
    setError(null);
    try {
      const name = displayName.trim();
      await onSave({
        code: code.trim(),
        // Edit clears with "" (the backend reads null as "leave as is");
        // create has nothing to keep, so an empty name stays null.
        displayName: name || (editing ? '' : null),
        active,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
      setSaving(false);
    }
  };

  const errorLine = error && (
    <p role="alert" className="text-destructive text-sm">
      {error}
    </p>
  );

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{editing ? `Company ${company?.code}` : 'New company code'}</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="planner-company-code">
              Code <span className="text-destructive">*</span>
            </Label>
            <Input
              id="planner-company-code"
              value={code}
              maxLength={32}
              disabled={editing}
              autoFocus={!editing}
              aria-invalid={!editing && Boolean(error)}
              onChange={(e) => setCode(e.target.value)}
            />
            {!editing && errorLine}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="planner-company-name">Display name</Label>
            <Input
              id="planner-company-name"
              value={displayName}
              maxLength={200}
              autoFocus={editing}
              onChange={(e) => setDisplayName(e.target.value)}
            />
            {editing && errorLine}
          </div>
          {editing && (
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="planner-company-active">Active</Label>
              <Switch id="planner-company-active" checked={active} onCheckedChange={setActive} />
            </div>
          )}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button onClick={() => void handleSave()} disabled={!valid || saving}>
            {saving ? 'Saving…' : editing ? 'Save' : 'Create'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
