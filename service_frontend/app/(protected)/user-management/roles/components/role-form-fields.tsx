'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import type { UseFormReturn } from 'react-hook-form';
import { Info, UserPlus } from 'lucide-react';
import { toast } from '@/lib/toast';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { FormControl, FormField, FormItem, FormMessage } from '@/components/ui/form';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { FormRow } from '@/components/platform/resource-form';
import { MultiSelect } from '@/components/platform/multi-select';
import { ResourceList } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import { useFx } from '@/hooks/use-fx';
import { keysForResource, mergeResourceGrants } from '@/lib/permissions';
import { roleService } from '@/services/role-service';
import type { PermissionCatalog, PermissionResource } from '@/types/permission';
import type { AssignableUser, RoleDetail, RoleUser } from '@/types/role';
import { groupPermissionsByModule } from './group-permissions';
import type { RoleFormValues } from './role-schema';
import { FxPermissionsTab } from './fx-permissions-tab';
import { useAssignedUsersList } from './use-assigned-users-list';

/* ─────────────────────────── Settings tab ─────────────────────────── */

export interface SettingsTabProps {
  form: UseFormReturn<RoleFormValues>;
  editing: boolean;
  role: RoleDetail | null;
  creating: boolean;
}

export function SettingsTab({ form, editing, role, creating }: SettingsTabProps) {
  const { formatDate } = useDatetime();
  return (
    <Card>
      <CardContent className="py-1">
        <FormRow label="Role name" required={editing}>
          {editing ? (
            <FormField
              control={form.control}
              name="name"
              render={({ field }) => (
                <FormItem className="max-w-sm">
                  <FormControl>
                    <Input placeholder="e.g. Event Manager" {...field} />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />
          ) : (
            (role?.name ?? '-')
          )}
        </FormRow>

        <FormRow label="Description">
          {editing ? (
            <FormField
              control={form.control}
              name="description"
              render={({ field }) => (
                <FormItem className="max-w-md">
                  <FormControl>
                    <Textarea
                      rows={3}
                      placeholder="What this role is for…"
                      {...field}
                    />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />
          ) : (
            <span className={role?.description ? '' : 'text-muted-foreground'}>
              {role?.description || '-'}
            </span>
          )}
        </FormRow>

        {/* Read-only: the server sets the system flag (FOSS-25); a client change is refused. */}
        <FormRow label="System role">
          {role?.isSystem ? (
            <Badge variant="secondary" appearance="light" size="sm">
              System role
            </Badge>
          ) : (
            <span className="text-muted-foreground">Custom role</span>
          )}
        </FormRow>

        {!creating && role && <FormRow label="Created">{formatDate(role.createdAt)}</FormRow>}
      </CardContent>
    </Card>
  );
}

/* ────────────────────────── Permissions tab ───────────────────────── */

interface PermissionResourceRowProps {
  resource: PermissionResource;
  editing: boolean;
  value: string[];
  onChange: (next: string[]) => void;
}

/**
 * One resource row: an actions MultiSelect (edit) or granted-action pills (read).
 * The implied-read rule (any write ⇒ read, locked) is applied in `onChange` via
 * `mergeResourceGrants`, so clearing `read` while a write is selected re-adds it.
 */
function PermissionResourceRow({ resource, editing, value, onChange }: PermissionResourceRowProps) {
  const options = resource.actions.map((a) => ({ label: a.actionLabel, value: a.key }));
  const selected = keysForResource(value, resource.resource);
  const labelOf = (key: string) => resource.actions.find((a) => a.key === key)?.actionLabel ?? key;

  return (
    <div className="grid grid-cols-1 items-center gap-2 border-b border-border py-3 last:border-0 sm:grid-cols-[220px_1fr] sm:gap-4">
      <span className="text-sm font-medium text-foreground">{resource.resourceLabel}</span>
      {editing ? (
        <MultiSelect
          options={options}
          value={selected}
          onChange={(next) => onChange(mergeResourceGrants(value, resource.resource, next))}
          placeholder="No access"
          searchPlaceholder="Search actions…"
          size="sm"
          className="max-w-sm"
        />
      ) : selected.length ? (
        <div className="flex flex-wrap items-center gap-1">
          {selected.map((key) => (
            <Badge key={key} variant="secondary" appearance="light" size="sm">
              {labelOf(key)}
            </Badge>
          ))}
        </div>
      ) : (
        <span className="text-sm text-muted-foreground">No access</span>
      )}
    </div>
  );
}

export interface PermissionsTabProps {
  form: UseFormReturn<RoleFormValues>;
  editing: boolean;
  catalog: PermissionCatalog;
}

/** Foundryx UIUX switch on: the tick-box grid; off: today's dropdowns. */
export function PermissionsTab(props: PermissionsTabProps) {
  return useFx() ? <FxPermissionsTab {...props} /> : <PermissionsTabLegacy {...props} />;
}

function PermissionsTabLegacy({ form, editing, catalog }: PermissionsTabProps) {
  // Group resources by owning module for section headers.
  const groups = useMemo(() => groupPermissionsByModule(catalog), [catalog]);

  return (
    <FormField
      control={form.control}
      name="permissionKeys"
      render={({ field }) => (
        <FormItem>
          <div className="flex flex-col gap-4">
            {groups.map((group) => (
              <Card key={group.module}>
                <CardContent className="py-1">
                  <p className="border-b border-border py-2.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {group.label}
                  </p>
                  {group.resources.map((resource) => (
                    <PermissionResourceRow
                      key={resource.resource}
                      resource={resource}
                      editing={editing}
                      value={field.value}
                      onChange={field.onChange}
                    />
                  ))}
                </CardContent>
              </Card>
            ))}
          </div>
        </FormItem>
      )}
    />
  );
}

/* ───────────────────────── Assigned Users tab ─────────────────────── */

export interface AssignedUsersTabProps {
  roleId: string | null;
  creating: boolean;
  /** The role's name, for the done toasts under the Foundryx UIUX switch. */
  roleName?: string;
}

export function AssignedUsersTab({ roleId, creating, roleName }: AssignedUsersTabProps) {
  // Foundryx UIUX switch only: done toasts with Undo. The requests are the
  // same in both looks; Undo sends the existing opposite request.
  const fx = useFx();
  const [assignable, setAssignable] = useState<AssignableUser[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);

  const loadAssignable = useCallback(async () => {
    if (roleId) setAssignable(await roleService.listAssignable(roleId));
  }, [roleId]);

  useEffect(() => {
    if (!creating) void loadAssignable();
  }, [creating, loadAssignable]);

  const reload = useCallback(async () => {
    setVersion((v) => v + 1);
    await loadAssignable();
  }, [loadAssignable]);

  const unassign = useCallback(
    async (user: RoleUser) => {
      if (!roleId) return;
      try {
        await roleService.removeUser(roleId, user.id);
      } catch (e) {
        // A refused removal (409 last active Admin, 403 permission ceiling)
        // leaves the user assigned and says why.
        toast.error(e instanceof Error ? e.message : 'Could not remove that user.');
        return;
      }
      if (fx) {
        // Undo sends the existing opposite request.
        const undo = async () => {
          try {
            await roleService.assignUsers(roleId, [user.id]);
          } catch (e) {
            toast.error(e instanceof Error ? e.message : 'Could not undo that.');
          }
          await reload();
        };
        toast.fxDone({
          what: `${user.name ?? user.email} removed from ${roleName ?? 'this role'}`,
          byWhom: 'you',
          undo: () => void undo(),
        });
      } else {
        toast.success('User unassigned.');
      }
      await reload();
    },
    [roleId, roleName, fx, reload],
  );

  const listConfig = useAssignedUsersList({ roleId: roleId ?? '', version, onUnassign: unassign });

  if (creating || !roleId) {
    return (
      <Card>
        <CardContent className="flex flex-col items-center justify-center gap-2 py-16 text-center">
          <Info className="size-8 text-muted-foreground" />
          <p className="text-sm font-medium">Assign users after creating the role</p>
          <p className="text-sm text-muted-foreground">
            Save this role first - you can then assign users to it from this tab.
          </p>
        </CardContent>
      </Card>
    );
  }

  const assignableOptions = assignable.map((u) => ({
    label: `${u.name ?? u.email} · ${u.email}`,
    value: u.id,
  }));

  async function assign() {
    if (!roleId || !picked.length) return;
    setBusy(true);
    try {
      await roleService.assignUsers(roleId, picked);
      if (fx) {
        const ids = picked;
        const first = assignable.find((u) => u.id === ids[0]);
        const who = ids.length === 1 && first ? (first.name ?? first.email) : `${ids.length} users`;
        toast.fxDone({
          what: `${who} added to ${roleName ?? 'this role'}`,
          byWhom: 'you',
          undo: () => void undoAssign(roleId, ids),
        });
      } else {
        toast.success(`Assigned ${picked.length} user(s).`);
      }
      setPicked([]);
      await reload();
    } finally {
      setBusy(false);
    }
  }

  // Undo for the fx done toast: the existing opposite request.
  async function undoAssign(rid: string, ids: string[]) {
    try {
      for (const id of ids) await roleService.removeUser(rid, id);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not undo that.');
    }
    await reload();
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-end gap-2">
        <MultiSelect
          options={assignableOptions}
          value={picked}
          onChange={setPicked}
          placeholder="Select users…"
          searchPlaceholder="Search users…"
          emptyText="No more users to assign."
          size="sm"
          className="w-full sm:w-64"
        />
        <Button variant="primary" size="sm" onClick={assign} disabled={busy || !picked.length}>
          <UserPlus />
          Assign user
        </Button>
      </div>
      <ResourceList config={listConfig} hideHeader />
    </div>
  );
}
