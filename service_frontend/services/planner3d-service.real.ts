/**
 * Real Planner 3D service - FastAPI staff routes under `/planner3d`
 * (`service_backend/modules/planner3d/routers/staff.py`).
 */
import { apiFetch } from '@/lib/api-client';
import type {
  Planner3dKeyCreated,
  Planner3dKeyItem,
  Planner3dReceiverCreated,
  Planner3dReceiverItem,
  Planner3dSettings,
} from '@/types/planner3d';
import type { ScheduledTask } from '@/components/platform/scheduled-tasks';
import type { Planner3dService } from './planner3d-service';

const BASE = '/planner3d';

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
  getSettings() {
    return apiFetch<Planner3dSettings>(`${BASE}/settings`);
  },
  async listScheduledTasks() {
    return (await apiFetch<{ data: ScheduledTask[] }>(`${BASE}/scheduled-tasks`)).data;
  },
  async runScheduledTask(key) {
    const res = await apiFetch<{ data: ScheduledTask[] }>(
      `${BASE}/scheduled-tasks/${encodeURIComponent(key)}/run`,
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
