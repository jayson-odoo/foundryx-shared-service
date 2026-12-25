/**
 * Real Planner 3D service - FastAPI staff routes under `/planner3d`
 * (`service_backend/modules/planner3d/routers/staff.py`).
 */
import { ApiError, apiFetch, apiFetchBlob } from '@/lib/api-client';
import type { ListQuery, ListResult } from '@/types/resource';
import type {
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
} from '@/types/planner3d';
import type { ScheduledTask } from '@/components/platform/scheduled-tasks';
import type { Planner3dService } from './planner3d-service';

const BASE = '/planner3d';

/** Tenant view = own jobs (module + `planner3d.jobs.read`); platform = every tenant. */
const JOBS: Record<Planner3dJobScope, string> = {
  tenant: `${BASE}/job-list`,
  platform: '/platform/planner3d/jobs',
};

function listParams(query: ListQuery): URLSearchParams {
  const p = new URLSearchParams();
  p.set('page', String(query.page));
  p.set('page_size', String(query.pageSize));
  if (query.search) p.set('search', query.search);
  if (query.sort) {
    p.set('sort_by', query.sort.id);
    p.set('sort_dir', query.sort.desc ? 'desc' : 'asc');
  }
  if (query.filter && query.filter.rules.length > 0) p.set('filter', JSON.stringify(query.filter));
  return p;
}

const enc = encodeURIComponent;

export const realPlanner3dService: Planner3dService = {
  async listKeys() {
    const res = await apiFetch<{ data: Planner3dKeyItem[] }>(`${BASE}/keys`);
    return res.data;
  },
  createKey(name) {
    return apiFetch<Planner3dKeyCreated>(`${BASE}/keys`, {
      method: 'POST',
      body: JSON.stringify({ name }),
    });
  },
  async listReceivers() {
    const res = await apiFetch<{ data: Planner3dReceiverItem[] }>(`${BASE}/receivers`);
    return res.data;
  },
  createReceiver(url, events) {
    return apiFetch<Planner3dReceiverCreated>(`${BASE}/receivers`, {
      method: 'POST',
      body: JSON.stringify({ url, events }),
    });
  },
  listJobs(scope, query) {
    return apiFetch<ListResult<Planner3dJobRow>>(`${JOBS[scope]}?${listParams(query).toString()}`);
  },
  jobAt(scope, query, index) {
    const p = listParams(query);
    p.delete('page');
    p.delete('page_size');
    p.set('index', String(index));
    return apiFetch<{ job: Planner3dJobRow | null; total: number }>(`${JOBS[scope]}/at?${p.toString()}`);
  },
  async getJob(scope, id) {
    try {
      return await apiFetch<Planner3dJobDetail>(`${JOBS[scope]}/${enc(id)}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return null;
      throw err;
    }
  },
  fileLink(scope, id, name) {
    return apiFetch<Planner3dFileLink>(`${JOBS[scope]}/${enc(id)}/files/${enc(name)}/link`);
  },
  fileBlob(scope, id, name, thumb) {
    return apiFetchBlob(`${JOBS[scope]}/${enc(id)}/files/${enc(name)}${thumb ? '?variant=thumb' : ''}`);
  },
  getSettings() {
    return apiFetch<Planner3dSettings>(`${BASE}/settings`);
  },
  settingsHistory(query) {
    return apiFetch<ListResult<Planner3dHistoryRow>>(`${BASE}/settings/history?${listParams(query).toString()}`);
  },
  exportSettingsHistory(query, columns, ids, timezone) {
    return apiFetchBlob(`${BASE}/settings/history/export`, {
      method: 'POST',
      body: JSON.stringify({
        columns,
        ids,
        timezone,
        search: query.search || undefined,
        sortBy: query.sort?.id,
        sortDir: query.sort && !query.sort.desc ? 'asc' : 'desc',
        filter: query.filter && query.filter.rules.length > 0 ? query.filter : undefined,
      }),
    });
  },
  async listScheduledTasks() {
    return (await apiFetch<{ data: ScheduledTask[] }>(`${BASE}/scheduled-tasks`)).data;
  },
  async runScheduledTask(key) {
    // FOSS-28: the ticks are platform-wide, so Run now is the platform route
    // (offered only to holders of the platform key, see PLANNER3D_TASK_SOURCE).
    const res = await apiFetch<{ data: ScheduledTask[] }>(
      `/platform/planner3d/scheduled-tasks/${encodeURIComponent(key)}/run`,
      { method: 'POST' },
    );
    return res.data;
  },
  updateSettings(body) {
    return apiFetch<Planner3dSettings>(`${BASE}/settings`, {
      method: 'PUT',
      body: JSON.stringify(body),
    });
  },
};
