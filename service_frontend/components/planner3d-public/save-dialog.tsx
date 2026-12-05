'use client';

/**
 * "Save your design" (PLANNER-3D-PUB-S3, approved flow v2 wording): Name, Mobile, Email and
 * ONE consent tick, empty until the customer ticks it. After Save the same dialog shows the
 * design link with a copy button, then the priced list. Every state ends in the link, a
 * refusal next to its field, or a plain reason with Try again; the design is never lost.
 */
import { useEffect, useState, type ReactNode } from 'react';
import { Check, Copy, LoaderCircleIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { useCopyToClipboard } from '@/hooks/use-copy-to-clipboard';
import { checkPerson, type PersonField, type RoomLine } from '@/lib/planner3d/save';
import type { PlannerPerson, PlannerSaveResult } from '@/types/planner3d-public';
import { PricedList } from './priced-list';

export interface SaveDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  consentText: string;
  lines: RoomLine[];
  /** A product's name by code while the catalogue still has it, else null. */
  nameOf: (code: string) => string | null;
  onSave: (person: PlannerPerson) => Promise<PlannerSaveResult>;
  /** Shown in the success state between the link and the priced list (render after Save, S5). */
  renderBlock?: ReactNode;
}

const FIELD_ERROR: Record<PersonField, string> = {
  name: 'Enter your name',
  mobile: 'Enter your mobile number',
  email: 'Enter a valid email',
  consent: 'Tick to agree',
};

const PERSON_FIELDS: PersonField[] = ['name', 'mobile', 'email', 'consent'];

const EMPTY_PERSON: PlannerPerson = { name: '', mobile: '', email: '' };

type Phase =
  | { kind: 'form' }
  | { kind: 'saving' }
  | { kind: 'done'; shareUrl: string }
  | { kind: 'failed'; message: string; retry: boolean };

export function SaveDialog({ open, onOpenChange, consentText, lines, nameOf, onSave, renderBlock = null }: SaveDialogProps) {
  // The person is never written to the browser, and is cleared once a Save succeeds: the next
  // visitor of a shared showroom tablet never sees, or saves under, the earlier details.
  const [person, setPerson] = useState<PlannerPerson>(EMPTY_PERSON);
  const [consent, setConsent] = useState(false);
  const [errors, setErrors] = useState<PersonField[]>([]);
  const [phase, setPhase] = useState<Phase>({ kind: 'form' });
  const { isCopied, error: copyError, copyToClipboard } = useCopyToClipboard();

  useEffect(() => {
    if (!open) return;
    setPhase({ kind: 'form' });
    setConsent(false);
    setErrors([]);
  }, [open]);

  const set = (field: keyof PlannerPerson, value: string) => {
    setPerson((p) => ({ ...p, [field]: value }));
    setErrors((e) => e.filter((f) => f !== field));
  };

  const submit = async () => {
    const bad = checkPerson(person, consent);
    setErrors(bad);
    if (bad.length > 0) return;
    setPhase({ kind: 'saving' });
    const result = await onSave(person);
    if (result.ok) {
      setPerson(EMPTY_PERSON);
      setPhase({ kind: 'done', shareUrl: result.saved.shareUrl });
      return;
    }
    if (result.kind === 'fields') {
      const known = result.fields.filter((f): f is PersonField => (PERSON_FIELDS as string[]).includes(f));
      if (known.length > 0) {
        setErrors(known);
        setPhase({ kind: 'form' });
        return;
      }
      // Room, products or layout refused: no retry, the same design would fail again.
      const message = result.fields.includes('room') ? 'Check the room size.' : 'Your design could not be saved.';
      setPhase({ kind: 'failed', message, retry: false });
      return;
    }
    if (result.kind === 'unavailable') {
      const names = result.codes.map(nameOf).filter((n): n is string => Boolean(n));
      const message =
        names.length > 0
          ? `No longer available: ${names.join(', ')}. Remove from your room and save again.`
          : 'Some products are no longer available. Remove them from your room and save again.';
      setPhase({ kind: 'failed', message, retry: false });
      return;
    }
    if (result.kind === 'busy') {
      setPhase({ kind: 'failed', message: 'Too many saves. Try again later.', retry: false });
      return;
    }
    setPhase({ kind: 'failed', message: 'Your design could not be saved.', retry: true });
  };

  const saving = phase.kind === 'saving';

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Save your design</DialogTitle>
        </DialogHeader>
        <DialogBody className="flex max-h-[75dvh] flex-col gap-4 overflow-y-auto">
          {phase.kind === 'done' ? (
            <>
              <div className="flex flex-col gap-2">
                <Label htmlFor="planner-design-link">Your design link</Label>
                <div className="flex items-center gap-2">
                  <Input
                    id="planner-design-link"
                    readOnly
                    value={phase.shareUrl}
                    onFocus={(e) => e.currentTarget.select()}
                    className="min-w-0 flex-1"
                  />
                  <Button
                    variant="outline"
                    mode="icon"
                    aria-label={isCopied ? 'Copied' : 'Copy link'}
                    onClick={() => copyToClipboard(phase.shareUrl)}
                  >
                    {isCopied ? <Check className="size-4 text-primary" /> : <Copy className="size-4" />}
                  </Button>
                </div>
                {copyError && <p className="text-sm text-destructive">Copy did not work. Select the link and copy it.</p>}
              </div>
              {renderBlock}
              <PricedList lines={lines} ticked={Boolean(renderBlock)} />
            </>
          ) : (
            <form
              className="flex flex-col gap-4"
              noValidate
              onSubmit={(e) => {
                e.preventDefault();
                void submit();
              }}
            >
              {(['name', 'mobile', 'email'] as const).map((field) => (
                <div key={field} className="flex flex-col gap-2">
                  <Label htmlFor={`planner-save-${field}`}>
                    {field === 'name' ? 'Name' : field === 'mobile' ? 'Mobile' : 'Email'}
                  </Label>
                  <Input
                    id={`planner-save-${field}`}
                    type={field === 'email' ? 'email' : field === 'mobile' ? 'tel' : 'text'}
                    inputMode={field === 'mobile' ? 'tel' : undefined}
                    autoComplete={field === 'name' ? 'name' : field}
                    value={person[field]}
                    disabled={saving}
                    aria-invalid={errors.includes(field) || undefined}
                    aria-describedby={errors.includes(field) ? `planner-save-${field}-error` : undefined}
                    onChange={(e) => set(field, e.target.value)}
                  />
                  {errors.includes(field) && (
                    <p id={`planner-save-${field}-error`} className="text-sm text-destructive">
                      {FIELD_ERROR[field]}
                    </p>
                  )}
                </div>
              ))}
              <div className="flex flex-col gap-2">
                <div className="flex items-start gap-2">
                  <Checkbox
                    id="planner-save-consent"
                    checked={consent}
                    disabled={saving}
                    aria-invalid={errors.includes('consent') || undefined}
                    onCheckedChange={(v) => {
                      setConsent(v === true);
                      setErrors((e) => e.filter((f) => f !== 'consent'));
                    }}
                  />
                  <Label htmlFor="planner-save-consent" variant="secondary" className="leading-snug">
                    {consentText}
                  </Label>
                </div>
                {errors.includes('consent') && <p className="text-sm text-destructive">{FIELD_ERROR.consent}</p>}
              </div>
              {phase.kind === 'failed' && (
                <p role="alert" className="text-sm text-destructive">
                  {phase.message}
                </p>
              )}
              <Button type="submit" variant="primary" size="lg" className="h-12 w-full" disabled={saving}>
                {saving && <LoaderCircleIcon className="animate-spin" />}
                {phase.kind === 'failed' && phase.retry ? 'Try again' : 'Save'}
              </Button>
            </form>
          )}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
