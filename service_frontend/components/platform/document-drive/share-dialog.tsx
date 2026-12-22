'use client';

/**
 * Share dialog (plan sprint-3/05, Google-Drive model). A target has ONE stable
 * link; this dialog ensures it on open and edits it in place:
 *   - "People with access" - add named users, each with their own View/Edit role.
 *   - "General access" - Restricted | Anyone in the workspace | Anyone with the
 *     link, with a role; the Public option is hidden when the tenant ceiling is
 *     off. Editor is locked everywhere for a user without documents.manage
 *     (edit lets the holder upload, which is manage work) and for Public when
 *     ceiling=view (foolproof - can't configure a guaranteed rejection).
 *   - Advanced - expiry, password, and (public-edit) upload caps.
 * The copyable link never changes when access is edited (Google semantics).
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, Copy, Globe, Link2, Lock, Loader2, Users, X } from 'lucide-react';
import { Alert, AlertIcon, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { PRESSED_CLASS } from '@/components/ui/primitive-classes';
import { cn } from '@/lib/utils';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { SearchSelect } from '@/components/platform/search-select';
import { ClampedText } from '@/components/platform/clamped-text';
import { useCopyToClipboard } from '@/hooks/use-copy-to-clipboard';
import { useDatetime } from '@/hooks/use-datetime';
import { useFx } from '@/hooks/use-fx';
import { documentService } from '@/services/document-service';
import { FxShareAdvanced } from './fx-share-advanced';
import { shareExpiryDay, shareExpiryInstant, shareExpiryMinDay } from './share-expiry';
import type {
  PublicSharingPolicy,
  ShareCapability,
  ShareGeneralAccess,
  ShareRow,
  ShareUpdatePayload,
  ShareUser,
} from '@/types/documents';

export interface ShareTarget {
  kind: 'file' | 'folder';
  id: string;
  name: string;
}

const ROLE_OPTIONS = [
  { value: 'view', label: 'Viewer' },
  { value: 'edit', label: 'Editor' },
];

export function ShareDialog({
  target,
  ceiling,
  canManage,
  onClose,
}: {
  target: ShareTarget | null;
  ceiling: PublicSharingPolicy;
  canManage: boolean;
  onClose: () => void;
}) {
  return (
    <Dialog open={target !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] w-[calc(100vw-2rem)] overflow-y-auto sm:max-w-lg">
        {target && <Body target={target} ceiling={ceiling} canManage={canManage} />}
      </DialogContent>
    </Dialog>
  );
}

function Body({
  target,
  ceiling,
  canManage,
}: {
  target: ShareTarget;
  ceiling: PublicSharingPolicy;
  canManage: boolean;
}) {
  const [share, setShare] = useState<ShareRow | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [userOptions, setUserOptions] = useState<ShareUser[]>([]);
  const { isCopied, copyToClipboard } = useCopyToClipboard();

  const publicOff = ceiling === 'off';
  const publicEditLocked = ceiling === 'view' || !canManage;

  useEffect(() => {
    documentService
      .ensureShare(target.kind, target.id)
      .then(setShare)
      .catch(() => setError('Could not open sharing for this item.'));
  }, [target.kind, target.id]);

  useEffect(() => {
    documentService.listShareUsers().then(setUserOptions).catch(() => setUserOptions([]));
  }, []);

  const patch = useCallback(
    async (body: ShareUpdatePayload) => {
      if (!share) return;
      setBusy(true);
      setError(null);
      try {
        setShare(await documentService.updateShare(share.id, body));
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not update sharing.');
      } finally {
        setBusy(false);
      }
    },
    [share],
  );

  const shareUrl = useMemo(() => {
    if (!share) return '';
    return typeof window !== 'undefined'
      ? `${window.location.origin}/public/documents/${share.token}`
      : share.url;
  }, [share]);

  if (error && !share) {
    return <p className="py-6 text-center text-sm text-destructive">{error}</p>;
  }
  if (!share) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        <Loader2 className="size-6 animate-spin" />
      </div>
    );
  }

  const accessOptions = [
    { value: 'restricted', label: 'Restricted - only people added below' },
    { value: 'workspace', label: 'Anyone in the workspace' },
    ...(publicOff ? [] : [{ value: 'public', label: 'Anyone with the link' }]),
  ];

  const peopleIds = new Set(share.people.map((p) => p.id));
  const addable = userOptions.filter((u) => !peopleIds.has(u.id));

  const setPeople = (people: ShareUser[]) =>
    patch({ people: people.map((p) => ({ userId: p.id, capability: (p.capability ?? 'view') as ShareCapability })) });

  const addPerson = (userId: string) => {
    const u = userOptions.find((x) => x.id === userId);
    if (!u) return;
    void setPeople([...share.people, { ...u, capability: 'view' }]);
  };
  const removePerson = (userId: string) =>
    void setPeople(share.people.filter((p) => p.id !== userId));
  const setPersonRole = (userId: string, capability: ShareCapability) =>
    void setPeople(share.people.map((p) => (p.id === userId ? { ...p, capability } : p)));

  const generalEditDisabled =
    !canManage || (share.generalAccess === 'public' && publicEditLocked);
  const roleOptions = (locked: boolean) =>
    ROLE_OPTIONS.map((o) => ({
      ...o,
      label: locked && o.value === 'edit' ? 'Editor (locked)' : o.label,
    }));

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h2 className="font-heading text-lg font-semibold">Share</h2>
        <p className="mt-0.5 flex items-center gap-1.5 text-sm text-muted-foreground">
          <Link2 className="size-4 shrink-0" />
          <ClampedText
            className="min-w-0"
            text={`${target.kind === 'folder' ? 'Folder' : 'File'} · ${target.name}`}
          />
        </p>
      </div>

      {/* People with access. `grid-cols-1` = minmax(0, 1fr): a long name truncates instead of widening the column past the dialog. */}
      <div className="grid grid-cols-1 gap-2">
        <Label className="flex items-center gap-1.5">
          <Users className="size-4" /> People with access
        </Label>
        <SearchSelect
          options={addable.map((u) => ({ value: u.id, label: u.name || u.email || u.id }))}
          value={null}
          onChange={addPerson}
          placeholder="Add people…"
          ariaLabel="Add people"
        />
        {share.people.length > 0 && (
          <ul className="grid grid-cols-1 gap-1.5">
            {share.people.map((p) => (
              <li key={p.id} className="flex items-center gap-2 rounded-md border px-2.5 py-1.5" data-testid="share-person">
                <ClampedText className="min-w-0 flex-1 text-sm" lines={1} text={p.name || p.email || p.id} />
                <div className={cn('shrink-0', !canManage && p.capability === 'edit' ? 'w-40' : 'w-24')}>
                  <SearchSelect
                    options={roleOptions(!canManage)}
                    value={p.capability ?? 'view'}
                    onChange={(v) => {
                      if (!canManage && v === 'edit') return;
                      setPersonRole(p.id, v as ShareCapability);
                    }}
                    ariaLabel="Person role"
                  />
                </div>
                <button
                  type="button"
                  className={cn(PRESSED_CLASS, 'shrink-0 rounded p-1 text-muted-foreground hover:bg-muted')}
                  onClick={() => removePerson(p.id)}
                  aria-label="Remove person"
                >
                  <X className="size-4" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* General access */}
      <div className="grid grid-cols-1 gap-2 border-t pt-3">
        <Label className="flex items-center gap-1.5">
          {share.generalAccess === 'public' ? <Globe className="size-4" /> : <Lock className="size-4" />}
          General access
        </Label>
        <div className="flex flex-wrap items-center gap-2">
          {/* Full row on a phone so the chosen access reads in full; the role picker wraps below. */}
          <div className="min-w-0 shrink grow basis-full sm:basis-0">
            <SearchSelect
              options={accessOptions}
              value={share.generalAccess}
              onChange={(v) => {
                const next = v as ShareGeneralAccess;
                // A stored Editor role the server would refuse as a new grant
                // (no Manage documents, or a public link under a view-only
                // ceiling) widens as Viewer instead.
                const wouldGiveEdit =
                  share.capability === 'edit' &&
                  next !== 'restricted' &&
                  ((!canManage && share.generalAccess === 'restricted') ||
                    (next === 'public' && publicEditLocked));
                void patch(wouldGiveEdit ? { generalAccess: next, capability: 'view' } : { generalAccess: next });
              }}
              ariaLabel="General access"
            />
          </div>
          {share.generalAccess !== 'restricted' && (
            <div className={cn('shrink-0', generalEditDisabled && share.capability === 'edit' ? 'w-40' : 'w-28')}>
              <SearchSelect
                options={roleOptions(generalEditDisabled)}
                value={share.capability}
                onChange={(v) => {
                  if (generalEditDisabled && v === 'edit') return;
                  patch({ capability: v as ShareCapability });
                }}
                ariaLabel="General role"
              />
            </div>
          )}
        </div>
        {publicOff && (
          <p className="text-xs text-muted-foreground">
            Public links are turned off for this workspace - enable them in Document settings.
          </p>
        )}
        {!canManage ? (
          <p className="text-xs text-warning">Edit access requires the Manage documents permission.</p>
        ) : (
          share.generalAccess === 'public' &&
          publicEditLocked && <p className="text-xs text-warning">Public links are view-only here.</p>
        )}
      </div>

      {/* Advanced */}
      <AdvancedOptions share={share} patch={patch} />

      {error && (
        <Alert variant="destructive" appearance="light">
          <AlertIcon><Lock /></AlertIcon>
          <AlertTitle>{error}</AlertTitle>
        </Alert>
      )}

      {/* Stable link */}
      <div className="flex items-center gap-2 border-t pt-3">
        <Input readOnly value={shareUrl} className="font-mono text-xs" data-testid="share-url" />
        <Button size="sm" onClick={() => copyToClipboard(shareUrl)} disabled={busy} data-testid="copy-link">
          {isCopied ? <Check className="size-4" /> : <Copy className="size-4" />}
          {isCopied ? 'Copied' : 'Copy link'}
        </Button>
      </div>
    </div>
  );
}

/**
 * Foundryx UIUX (slice W3-DOCS): expiry in the playbook date field (the same
 * instant for the same day), with the moment it stops working in 12-hour
 * form. Off renders the legacy body below. Both hold the expiry as a day in
 * the user's zone (`share-expiry.ts`).
 */
function AdvancedOptions(props: {
  share: ShareRow;
  patch: (body: ShareUpdatePayload) => Promise<void>;
}) {
  return useFx() ? <FxShareAdvanced {...props} /> : <AdvancedOptionsLegacy {...props} />;
}

function AdvancedOptionsLegacy({
  share,
  patch,
}: {
  share: ShareRow;
  patch: (body: ShareUpdatePayload) => Promise<void>;
}) {
  const { timeZone } = useDatetime();
  const [expiry, setExpiry] = useState(() => shareExpiryDay(share.expiresAt, timeZone) ?? '');
  // The switches open their field; the request goes out once a day is picked
  // or a password is set.
  const [expiryOpen, setExpiryOpen] = useState(share.expiresAt !== null);
  const [password, setPassword] = useState('');
  const [passwordOpen, setPasswordOpen] = useState(false);
  const todayStr = useMemo(() => shareExpiryMinDay(timeZone), [timeZone]);
  const isPublicEdit = share.generalAccess === 'public' && share.capability === 'edit';

  return (
    <div className="grid gap-3 rounded-md border bg-muted/30 p-3">
      <div className="flex items-center justify-between gap-2">
        <Label htmlFor="share-expiry" className="text-sm font-normal">Expiry date</Label>
        <Switch
          id="share-expiry"
          checked={expiryOpen}
          onCheckedChange={(on) => {
            setExpiryOpen(on);
            if (!on) {
              setExpiry('');
              if (share.expiresAt !== null) void patch({ expiresAt: null });
            } else if (expiry) {
              void patch({ expiresAt: shareExpiryInstant(expiry, timeZone) });
            }
          }}
        />
      </div>
      {expiryOpen && (
        <Input
          type="date"
          min={todayStr}
          value={expiry}
          aria-label="Expiry date"
          onChange={(e) => {
            setExpiry(e.target.value);
            if (e.target.value >= todayStr) {
              void patch({ expiresAt: shareExpiryInstant(e.target.value, timeZone) });
            }
          }}
        />
      )}

      <div className="flex items-center justify-between gap-2">
        <Label htmlFor="share-pw" className="flex items-center gap-1.5 text-sm font-normal">
          <Lock className="size-3.5" /> Password
        </Label>
        <Switch
          id="share-pw"
          checked={share.hasPassword || passwordOpen}
          onCheckedChange={(on) => {
            setPasswordOpen(on && !share.hasPassword);
            if (!on) {
              setPassword('');
              if (share.hasPassword) void patch({ password: null });
            }
          }}
        />
      </div>
      {passwordOpen && !share.hasPassword && (
        <div className="flex items-center gap-2">
          <Input
            type="text"
            value={password}
            placeholder="Set a password"
            aria-label="Share password"
            onChange={(e) => setPassword(e.target.value)}
          />
          <Button size="sm" disabled={!password.trim()} onClick={() => void patch({ password })}>
            Set
          </Button>
        </div>
      )}
      {share.hasPassword && (
        <p className="text-xs text-muted-foreground">Password is set. Toggle off to remove it.</p>
      )}

      {isPublicEdit && (
        <div className="grid grid-cols-2 gap-2">
          <div className="grid gap-1">
            <Label className="text-xs font-normal text-muted-foreground">Max uploads</Label>
            <Input
              type="number"
              min={1}
              defaultValue={share.maxUploads ?? ''}
              placeholder="50"
              onBlur={(e) => void patch({ maxUploads: e.target.value ? Number(e.target.value) : null })}
            />
          </div>
          <div className="grid gap-1">
            <Label className="text-xs font-normal text-muted-foreground">Max total MB</Label>
            <Input
              type="number"
              min={1}
              defaultValue={share.maxTotalMb ?? ''}
              placeholder="200"
              onBlur={(e) => void patch({ maxTotalMb: e.target.value ? Number(e.target.value) : null })}
            />
          </div>
        </div>
      )}
    </div>
  );
}
