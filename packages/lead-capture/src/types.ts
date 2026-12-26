/** What a host gives the package, and what the package answers. The published
 * mirror is `types/index.d.ts`; `test/types-drift.ts` keeps the two equal. */
import type { ComponentType, ReactNode } from 'react';
import type { LeadCaptureMessages } from './messages';
import type {
  LeadEvent,
  LeadField,
  LeadFieldList,
  LeadFormList,
  LeadFormQuestions,
  LeadReceiverCreated,
  LeadReceiverItem,
  LeadSourceItem,
} from './types/lead-capture';

/** `leads7d`: leads of the last 7 days, when the host can count them. */
export type LeadSource = LeadSourceItem & { leads7d?: number };

export type LeadChannel = 'facebook' | 'google' | 'google_forms';

/** One page of the Sources list. `page` starts at 0. */
export interface SourceQuery {
  page: number;
  pageSize: number;
  search?: string;
  sort?: { id: string; desc: boolean } | null;
  statuses: string[];
  platforms: string[];
}

export interface ConnectInput {
  /** Reconnect this source, or map its fields. */
  sourceId?: string;
  /** Opens on this channel's sign-in; the person chooses when omitted. */
  channel?: LeadChannel;
  /** `forms`: ends once the Page, account or form is chosen, for a host that
   * maps the fields itself. */
  stopAfter?: 'forms';
}

export interface ConnectResult {
  sourceId: string | null;
  /** `true` = connected; `false` = the person closed the setup. */
  finished: boolean;
}

export interface LeadReceiverCalls {
  list(): Promise<LeadReceiverItem[]>;
  /** Answers the signing secret ONCE. */
  create(url: string, events: LeadEvent[]): Promise<LeadReceiverCreated>;
  sendTest(receiverId: string): Promise<void>;
  remove(receiverIds: string[]): Promise<void>;
  /** The address a pull-only product reads its leads from. */
  pullUrl: string;
}

export type DeliveredLeadStatus = 'NONE' | 'PENDING' | 'RETRYING' | 'SUCCESS' | 'FAILED';

/** A lead and how its sending to the host's receivers went. */
export interface DeliveredLead {
  id: string;
  sourceId: string;
  sourceName: string;
  platform: string;
  formId: string | null;
  formName: string | null;
  name: string | null;
  email: string | null;
  phone: string | null;
  isTest: boolean;
  duplicateOf: string | null;
  receivedAt: string;
  /** The worst of the receivers in use; `NONE` = never sent. */
  deliveryStatus: DeliveredLeadStatus;
  lastAttemptAt: string | null;
  lastError: string | null;
  /** `sendAgain` would send something now. */
  canResend: boolean;
}

/** One page of the delivered leads. `page` starts at 0. */
export interface DeliveredLeadQuery {
  page: number;
  pageSize: number;
  search?: string;
  sort?: { id: string; desc: boolean } | null;
  platforms: string[];
  /** Each a source's id, or `<id>~<time>` for only its leads from then on. */
  sourceIds: string[];
  statuses: string[];
  isTest?: boolean;
  /** ISO times. */
  receivedFrom?: string;
  receivedTo?: string;
}

export interface DeliveredLeadCalls {
  /** `signal` fires once nobody waits for the answer any more. */
  list(query: DeliveredLeadQuery, signal?: AbortSignal): Promise<{ data: DeliveredLead[]; total: number }>;
  sendAgain(leadId: string): Promise<DeliveredLead>;
}

/** The one object a host gives every screen (plain functions: the screens pass
 * them around without the object). `createKeyAdapter` builds it for a
 * host that forwards the shared service's public routes. */
export interface LeadCaptureAdapter {
  listSources(query: SourceQuery): Promise<{ data: LeadSource[]; total: number }>;
  allSources(): Promise<LeadSource[]>;
  disconnect(sourceId: string): Promise<void>;
  createConnectSession(input: ConnectInput & { returnOrigin: string }): Promise<{ url: string }>;
  listForms(sourceId: string): Promise<LeadFormList>;
  formQuestions(sourceId: string, formId: string): Promise<LeadFormQuestions>;
  saveFieldMap(sourceId: string, formId: string, map: Record<string, string | null>): Promise<LeadSource>;
  getFields(): Promise<LeadFieldList>;
  saveFields(fields: LeadField[]): Promise<LeadFieldList>;
  /** True when sources carry `leads7d`; the column shows only then. */
  countsLeads?: boolean;
  /** Google Forms: bring in every answer sent before the form was connected.
   * The menu item shows only when this is given. */
  importExisting?(sourceId: string): Promise<void>;
  /** The keys of the channels that are on now (`GET /channels`). A Google Form
   * whose channel is off shows so and offers nothing the service refuses.
   * Without it every channel counts as on. */
  channels?(): Promise<string[]>;
  /** Only for `LeadDelivery`. */
  receivers?: LeadReceiverCalls;
  /** Only for `LeadDeliveries`. */
  deliveredLeads?: DeliveredLeadCalls;
}

export interface LeadCaptureAccess {
  view: boolean;
  manage: boolean;
}

export interface LeadCaptureProps {
  adapter: LeadCaptureAdapter;
  /** A new `id` drops everything loaded and reads again. */
  company?: { id: string; name: string };
  /** Display only: the host's server checks the same right on every call. */
  access: LeadCaptureAccess;
  /** BCP 47, for dates; day/month/year when omitted. */
  language?: string;
  /** The host's own words; English for any key left out. */
  messages?: Partial<LeadCaptureMessages>;
  /** IANA; the browser's when omitted. */
  timeZone?: string;
  className?: string;
  /** The host draws the page title. */
  hideHeader?: boolean;
}

export interface HostSource {
  id: string;
  name: string;
  account?: string | null;
  status: 'LIVE' | 'WAITING_FOR_TEST' | 'NEEDS_RECONNECT' | 'DISCONNECTED';
  lastLeadAt?: string | null;
  createdAt: string;
}

export interface HostSourceKind {
  key: string;
  /** Shown as the Channel, in the filter and in the Create menu. */
  label: string;
  icon?: ComponentType<{ className?: string }>;
  list(): Promise<HostSource[]>;
  create: { render(ctx: { done(): void; cancel(): void }): ReactNode } | { open(): void };
  onOpen?(id: string): void;
  actions?: Array<{ key: string; label: string; needsManage?: boolean; run(id: string): Promise<void> | void }>;
}

export interface LeadSourcesProps extends LeadCaptureProps {
  /** The host's own kinds of source, listed beside the shared service's. */
  hostKinds?: HostSourceKind[];
  onOpenSource?: (source: LeadSource) => void;
  /** The address of a source's page; the row becomes a link. */
  sourceHref?: (source: LeadSource) => string;
  /** Where "Map fields" goes; the hosted setup page when omitted. */
  onMapFields?: (sourceId: string) => void;
  /** Adds "Disconnect" to a source's menu. */
  allowDisconnect?: boolean;
}

export interface LeadFieldsProps extends LeadCaptureProps {
  /** The host publishes its fields from its own server. */
  hideFieldList?: boolean;
  /** Lists only this source's forms. */
  initialSourceId?: string;
}
