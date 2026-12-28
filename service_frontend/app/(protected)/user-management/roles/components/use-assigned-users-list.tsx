'use client';

/** The users holding one role, as an embedded Resource list. The endpoint
 * returns the whole set for a search, so sorting and paging happen here. */
import { useMemo } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import type { ColumnDef } from '@tanstack/react-table';
import { TextSearch, UserMinus } from 'lucide-react';
import type { FilterFieldDef } from '@/types/resource';
import type { RoleUser } from '@/types/role';
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import { useDatetime } from '@/hooks/use-datetime';
import { useMediaQuery } from '@/hooks/use-media-query';
import { roleService } from '@/services/role-service';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import type {
  ResourceAction,
  ResourceListConfig,
} from '@/components/platform/resource-list';
import { embeddedListConfig } from '@/components/platform/resource-list/embedded-list-config';
import { StatusBadge } from '@/components/platform/status-badge';
import { userFormPath } from '../../users/components/paths';
import { ASSIGNED_USER_STATUS_REGISTRY } from './assigned-user-status';

const spec: ClientListSpec<RoleUser> = {
  searchText: (u) => [u.name ?? '', u.email],
  value: (u, field) => {
    switch (field) {
      case 'name':
        return (u.name ?? '').toLowerCase();
      case 'email':
        return u.email.toLowerCase();
      case 'joined':
        return u.assignedAt;
      case 'status':
        return u.status;
      default:
        return null;
    }
  },
};

const FILTER_FIELDS: FilterFieldDef[] = [
  { field: 'name', label: 'Name', type: 'text' },
  { field: 'email', label: 'Email', type: 'text' },
  {
    field: 'status',
    label: 'Status',
    type: 'enum',
    options: Object.entries(ASSIGNED_USER_STATUS_REGISTRY).map(
      ([value, { label }]) => ({ value, label }),
    ),
  },
];

function header(title: string): ColumnDef<RoleUser>['header'] {
  return function Header({ column }) {
    return <DataGridColumnHeader title={title} column={column} />;
  };
}

export interface UseAssignedUsersListParams {
  roleId: string;
  /** Changes after an assign, an unassign or an undo: the list reads again. */
  version: number;
  /** The role is being edited: a click on a row must not leave the page. */
  editing: boolean;
  onAssign: () => void;
  onViewText: (user: RoleUser) => void;
  onUnassign: (user: RoleUser) => Promise<void>;
}

export function useAssignedUsersList({
  roleId,
  version,
  editing,
  onAssign,
  onViewText,
  onUnassign,
}: UseAssignedUsersListParams): ResourceListConfig<RoleUser> {
  const router = useRouter();
  const { formatDmyDateTime } = useDatetime();
  const isPhone = useMediaQuery('(max-width: 639px)');

  return useMemo<ResourceListConfig<RoleUser>>(() => {
    const actions: ResourceAction<RoleUser>[] = [
      {
        id: 'view-text',
        label: 'View full text',
        icon: TextSearch,
        surfaces: { row: true },
        run: (rows) => rows[0] && onViewText(rows[0]),
      },
      {
        id: 'unassign',
        label: 'Unassign',
        icon: UserMinus,
        // The server asks for the same permission.
        permission: 'roles.update',
        surfaces: { row: true },
        run: (rows) => (rows[0] ? onUnassign(rows[0]) : undefined),
      },
    ];
    const columns: ColumnDef<RoleUser>[] = [
      {
        id: 'name',
        accessorFn: (u) => u.name,
        meta: { headerTitle: 'Name', primary: true },
        header: header('Name'),
        cell: ({ row }) => (
          <Link
            href={userFormPath(row.original.id)}
            onClick={(e) => e.stopPropagation()}
            className="block min-w-0 font-medium text-foreground transition-colors hover:text-primary"
          >
            <ClampedText text={row.original.name ?? '-'} lines={1} />
          </Link>
        ),
        // The first column stays in view on a phone: leave room for a whole time beside it.
        size: isPhone ? 120 : 180,
        enableSorting: true,
      },
      {
        id: 'email',
        accessorFn: (u) => u.email,
        meta: { headerTitle: 'Email' },
        header: header('Email'),
        cell: ({ row }) => (
          <ClampedText
            text={row.original.email}
            lines={1}
            className="text-sm text-muted-foreground"
          />
        ),
        size: 230,
        enableSorting: true,
      },
      {
        id: 'joined',
        accessorFn: (u) => u.assignedAt,
        meta: { headerTitle: 'Joined' },
        header: header('Joined'),
        cell: ({ row }) => (
          <ClampedText
            text={formatDmyDateTime(row.original.assignedAt)}
            lines={1}
            className="text-sm text-muted-foreground"
          />
        ),
        size: 210,
        enableSorting: true,
      },
      {
        id: 'status',
        accessorFn: (u) => u.status,
        meta: { headerTitle: 'Status' },
        header: header('Status'),
        cell: ({ row }) => (
          <StatusBadge
            status={row.original.status}
            registry={ASSIGNED_USER_STATUS_REGISTRY}
          />
        ),
        size: 120,
        enableSorting: true,
      },
      {
        id: 'actions',
        meta: { reorderable: false },
        header: () => null,
        cell: ({ row, table }) => (
          <div
            onClick={(e) => e.stopPropagation()}
            className="flex justify-end"
          >
            <ActionMenu
              actions={actions}
              rows={[row.original]}
              runtime={{ reload: table.options.meta?.reload ?? (() => {}) }}
              surface="row"
            />
          </div>
        ),
        size: 50,
        enableSorting: false,
        enableHiding: false,
        enableResizing: false,
      },
    ];

    return {
      ...embeddedListConfig<RoleUser>({
        viewKey: 'roles.assigned-users',
        columns,
        getRowId: (u) => u.id,
        // '#': no way out by a stray click while the role has unsaved edits.
        rowHref: (u) => (editing ? '#' : userFormPath(u.id)),
        fetcher: async (query) => {
          void version; // a new version is a new fetcher, so the list reads again
          return applyClientQuery(
            await roleService.getAssignedUsers(roleId, query.search),
            query,
            spec,
          );
        },
        actions,
        searchPlaceholder: 'Search assigned users…',
        defaultSort: { id: 'joined', desc: true },
        createLabel: 'Assign user',
        createPermission: 'roles.update',
        onCreate: onAssign,
      }),
      // Not `rowHref`: that adds this list's state to the address, and the
      // user's page would read it as the Users list it was opened from.
      onRowSelect: editing
        ? undefined
        : (u) => router.push(userFormPath(u.id)),
      filterFields: FILTER_FIELDS,
      createVariant: 'outline',
      enableStatusViews: false,
      pinRowActions: true,
    };
  }, [
    isPhone,
    roleId,
    version,
    editing,
    onAssign,
    onViewText,
    onUnassign,
    formatDmyDateTime,
    router,
  ]);
}
