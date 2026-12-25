/** Planner 3D staff wire shapes (lane PLANNER-3D-S1): keys + webhook receivers.
 *  Backend: `service_backend/modules/planner3d/schemas.py`. */
import type { HistoryEntry } from '@/types/record-history';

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

/* ── SS-PLANNER3D-JOBS-LIST: admin Jobs list + read-only detail ──────────────
 * Backend: `AdminJobRow` / `AdminJobDetail` in modules/planner3d/schemas.py. */

export type Planner3dJobKind = 'model' | 'render' | 'convert';
export type Planner3dJobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';

/** Which list: the signed-in tenant's own jobs, or every tenant's (operator). */
export type Planner3dJobScope = 'tenant' | 'platform';

export interface Planner3dJobError {
  code: string;
  message: string;
}

export interface Planner3dJobRow {
  id: string;
  /** Operator view only. */
  tenantId: string | null;
  tenantName: string | null;
  kind: Planner3dJobKind;
  status: Planner3dJobStatus;
  engine: string | null;
  productCode: string | null;
  /** API key name (gateway jobs) or user name (staff jobs) - never the key itself. */
  submittedBy: string | null;
  submittedVia: 'key' | 'user' | null;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  durationSeconds: number | null;
  /** Requeues after a lost worker; a clean run is 0. */
  attempts: number;
  /** US$ the engine reported for the kept candidates; null = not reported. */
  costUsd: number | null;
  /** Candidate .glb count on a model job; null for render/convert. */
  candidates: number | null;
  error: Planner3dJobError | null;
}

export interface Planner3dJobFile {
  name: string;
  role: string;
  mime: string;
  size: number;
  approved: boolean;
  costUsd: number | null;
}

export interface Planner3dJobDetail extends Planner3dJobRow {
  company: string | null;
  dimensionsMm: { length: number; width: number; height: number } | null;
  computeSeconds: number | null;
  approvedCandidate: string | null;
  sourceJobId: string | null;
  inputs: Planner3dJobFile[];
  outputs: Planner3dJobFile[];
}

export interface Planner3dFileLink {
  url: string;
  expiresAt: string;
}

export const PLANNER3D_JOB_KIND_LABELS: Record<Planner3dJobKind, string> = {
  model: 'Model',
  render: 'Render',
  convert: 'Convert',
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
  /** Renders one saved design may start from the public page (PLANNER-3D-PUB-S5). */
  publicRendersPerDesign: number;
  /** Design renders the public page may start per UTC day, all designs together. */
  publicDailyRenders: number;
  /** Test tenants: Render shows on the public page with sample pictures (no worker needed). */
  stubRendersOnPublicPage: boolean;
  /** Read only: with a pull worker configured the sample renders switch has no effect. */
  workerConfigured: boolean;
  /** The tenant's public planner link code (`/p/<code>/planner`); null until set. */
  plannerCode: string | null;
  /** The designer studio (DESIGNER-3D-FINISH): opened by CRM users / by guests. OFF until turned on. */
  studioStaffEnabled: boolean;
  studioPublicEnabled: boolean;
  /** Designs the public designer page may start per UTC day. */
  studioDailyStarts: number;
  /** The same per hour and connection. */
  studioHourlyStarts: number;
  /** Paid AI room pictures in the designer (DESIGNER-3D-AI-RENDER). OFF until turned on. */
  studioPicturesEnabled: boolean;
  geminiConnectionId: string | null;
  /** The tenant's Gemini connections (the key itself never leaves the backend). */
  geminiConnections: Planner3dConnectionOption[];
  picturesThisMonth: number;
  picturesSpentThisMonthUsd: number;
}

/** One change of the AI room pictures settings, with the connection each name is of (null once it is gone). */
export interface Planner3dHistoryRow extends HistoryEntry {
  fromConnectionId: string | null;
  toConnectionId: string | null;
}

export interface Planner3dSettingsUpdate {
  modelEngine: Planner3dEngine;
  anthropicConnectionId: string | null;
  jobCapUsd: number;
  monthlyCapUsd: number;
  publicPlannerEnabled: boolean;
  /** PLANNER-3D-PUB-S5: absent = keep the saved value. */
  publicRendersPerDesign?: number;
  publicDailyRenders?: number;
  stubRendersOnPublicPage?: boolean;
  /** PLANNER-CODE-SETTING: absent = keep the saved code. */
  plannerCode?: string;
  /** Absent = keep the saved value. */
  studioStaffEnabled?: boolean;
  studioPublicEnabled?: boolean;
  studioDailyStarts?: number;
  studioHourlyStarts?: number;
  studioPicturesEnabled?: boolean;
  /** Absent = keep the saved connection; null = none. */
  geminiConnectionId?: string | null;
}

export const PLANNER3D_ENGINE_LABELS: Record<Planner3dEngine, string> = {
  claude: 'Claude',
};
