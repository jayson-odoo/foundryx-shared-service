/** Planner 3D staff wire shapes (lane PLANNER-3D-S1): keys + webhook receivers.
 *  Backend: `service_backend/modules/planner3d/schemas.py`. */

export interface Planner3dKeyItem {
  id: string;
  name: string;
  keyMasked: string;
  createdAt: string;
  lastUsedAt: string | null;
  revokedAt: string | null;
}

/** Create answer - the full key, shown ONCE. */
export interface Planner3dKeyCreated extends Planner3dKeyItem {
  key: string;
}

export type Planner3dEvent = 'model.candidates_ready' | 'model.ready' | 'design.saved';

export interface Planner3dReceiverItem {
  id: string;
  url: string;
  events: Planner3dEvent[];
  createdAt: string;
  lastSuccessAt: string | null;
}

/** Create answer - the signing secret, shown ONCE. */
export interface Planner3dReceiverCreated extends Planner3dReceiverItem {
  secret: string;
}

export const PLANNER3D_EVENT_LABELS: Record<Planner3dEvent, string> = {
  'model.candidates_ready': 'Candidate models ready',
  'model.ready': 'Approved model ready',
  'design.saved': 'Design saved',
};

/** Planner 3D settings (SS-PLANNER3D-CLAUDE-WORKER) - `GET/PUT /planner3d/settings`.
 * Claude is the only model engine (the GPU / TripoSR engine is dropped). */
export type Planner3dEngine = 'claude';

export interface Planner3dConnectionOption {
  id: string;
  name: string;
}

export interface Planner3dSettings {
  modelEngine: Planner3dEngine;
  anthropicConnectionId: string | null;
  anthropicConnectionName: string | null;
  jobCapUsd: number;
  monthlyCapUsd: number;
  spentThisMonthUsd: number;
  /** The tenant's Anthropic connections (the key itself never leaves the backend). */
  connections: Planner3dConnectionOption[];
  /** The public bathroom planner page (PLANNER-3D-PUBLIC-S1); OFF until turned on. */
  publicPlannerEnabled: boolean;
}

export interface Planner3dSettingsUpdate {
  modelEngine: Planner3dEngine;
  anthropicConnectionId: string | null;
  jobCapUsd: number;
  monthlyCapUsd: number;
  publicPlannerEnabled: boolean;
}

export const PLANNER3D_ENGINE_LABELS: Record<Planner3dEngine, string> = {
  claude: 'Claude',
};
