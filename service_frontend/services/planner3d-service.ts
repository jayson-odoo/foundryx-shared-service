/**
 * Planner 3D service - the boundary the 3D Planner Keys and Receivers screens
 * talk to (lane PLANNER-3D-S1). The barrel binds the REAL api-client
 * implementation. Every call is the signed-in tenant's own data (the backend
 * scopes by the JWT).
 */
import type { ListQuery, ListResult } from '@/types/resource';
import type {
  Planner3dEvent,
  Planner3dFileLink,
  Planner3dHistoryRow,
  Planner3dJobDetail,
  Planner3dJobRow,
  Planner3dJobScope,
  Planner3dKeyCreated,
  Planner3dKeyItem,
  Planner3dReceiverCreated,
  Planner3dReceiverItem,
  Planner3dSettings,
  Planner3dSettingsUpdate,
} from '@/types/planner3d';
import type { ScheduledTask } from '@/components/platform/scheduled-tasks';
import { realPlanner3dService } from './planner3d-service.real';

export interface Planner3dService {
  listKeys(): Promise<Planner3dKeyItem[]>;
  /** Returns the full key ONCE. */
  createKey(name: string): Promise<Planner3dKeyCreated>;
  listReceivers(): Promise<Planner3dReceiverItem[]>;
  /** Returns the signing secret ONCE. */
  createReceiver(url: string, events: Planner3dEvent[]): Promise<Planner3dReceiverCreated>;
  /** Jobs list, server-side paging / sort / filter / search (SS-PLANNER3D-JOBS-LIST). */
  listJobs(scope: Planner3dJobScope, query: ListQuery): Promise<ListResult<Planner3dJobRow>>;
  /** The row at `index` of the same filtered, sorted list (record prev/next). */
  jobAt(scope: Planner3dJobScope, query: ListQuery, index: number): Promise<{ job: Planner3dJobRow | null; total: number }>;
  /** null = not found (or another tenant's). */
  getJob(scope: Planner3dJobScope, id: string): Promise<Planner3dJobDetail | null>;
  /** A fresh signed link (1 hour) for a result file. */
  fileLink(scope: Planner3dJobScope, id: string, name: string): Promise<Planner3dFileLink>;
  /** A file's bytes through the authed route; `thumb` = a small preview of an image. */
  fileBlob(scope: Planner3dJobScope, id: string, name: string, thumb: boolean): Promise<Blob>;

  getSettings(): Promise<Planner3dSettings>;
  updateSettings(body: Planner3dSettingsUpdate): Promise<Planner3dSettings>;
  /** Changes of the AI room pictures settings, newest first. */
  settingsHistory(query: ListQuery): Promise<ListResult<Planner3dHistoryRow>>;
  /** The same rows and columns as an Excel file; times in `timeZone`. */
  exportSettingsHistory(query: ListQuery, columns: string[], ids: string[] | undefined, timeZone: string): Promise<Blob>;
  listScheduledTasks(): Promise<ScheduledTask[]>;
  /** Starts one task; answers the list after it. */
  runScheduledTask(key: string): Promise<ScheduledTask[]>;
}

export const planner3dService: Planner3dService = realPlanner3dService;
