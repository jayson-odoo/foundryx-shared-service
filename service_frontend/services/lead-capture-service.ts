/**
 * Lead Capture service - the boundary the Lead Capture screens talk to (lane
 * L-D, AC-64-57). The barrel binds the REAL api-client implementation. Every
 * call is the signed-in company's own data (the backend scopes by the JWT).
 */
import type {
  LeadEvent,
  LeadField,
  LeadFieldList,
  LeadFormList,
  LeadFormQuestions,
  LeadKeyCreated,
  LeadKeyScope,
  LeadKeyItem,
  LeadReceiverCreated,
  LeadReceiverItem,
  LeadSourceItem,
} from '@foundryx/lead-capture/types/lead-capture';
import type { ScheduledTask } from '@/components/platform/scheduled-tasks';
import type { LeadCleanUp } from '@/types/lead-clean-up';
import type { HistoryEntry } from '@/types/record-history';
import { BASE_URL } from '@/lib/api-client';
import { realLeadCaptureService } from './lead-capture-service.real';

export interface LeadCaptureService {
  listKeys(): Promise<LeadKeyItem[]>;
  /** Returns the full key ONCE. */
  createKey(name: string, scope: LeadKeyScope): Promise<LeadKeyCreated>;

  listReceivers(): Promise<LeadReceiverItem[]>;
  /** Returns the signing secret ONCE. */
  createReceiver(url: string, events: LeadEvent[]): Promise<LeadReceiverCreated>;
  /** Queue one signed test delivery to the receiver. */
  sendTestPush(receiverId: string): Promise<void>;
  /** Remove every receiver at once (switch to pull only). */
  removeReceivers(ids: string[]): Promise<void>;

  getFields(): Promise<LeadFieldList>;
  /** Replace the product's field list; `[]` = back to the defaults. */
  saveFields(fields: LeadField[]): Promise<LeadFieldList>;

  getCleanUp(): Promise<LeadCleanUp>;
  saveCleanUp(enabled: boolean, days: number): Promise<LeadCleanUp>;
  getCleanUpHistory(): Promise<HistoryEntry[]>;

  listScheduledTasks(): Promise<ScheduledTask[]>;
  /** Runs one task now; answers the list after the run. */
  runScheduledTask(key: string): Promise<ScheduledTask[]>;

  listSources(): Promise<LeadSourceItem[]>;
  /** The Page's Instant Forms, read from Meta. */
  listForms(sourceId: string): Promise<LeadFormList>;
  formQuestions(sourceId: string, formId: string): Promise<LeadFormQuestions>;
  /** Save one form's map (`formId` "*" = every form of the Page). */
  saveFieldMap(
    sourceId: string,
    formId: string,
    map: Record<string, string | null>,
  ): Promise<LeadSourceItem>;
}

export const leadCaptureService: LeadCaptureService = realLeadCaptureService;

/** The address a pull-only product reads its leads from (key-authed gateway). */
export function leadsPullUrl(): string {
  return `${BASE_URL.replace(/\/$/, '')}/api/v1/lead-capture/leads`;
}
