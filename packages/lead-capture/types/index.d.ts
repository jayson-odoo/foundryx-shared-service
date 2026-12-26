/** Public API of @foundryx/lead-capture. */
import type { ComponentType, JSX, ReactNode } from 'react';

// ---- What the service answers ---------------------------------------------

export type LeadSourceStatus = 'DRAFT' | 'WAITING_FOR_TEST' | 'LIVE' | 'NEEDS_RECONNECT' | 'DISCONNECTED';

export interface LeadFormNotice {
  formId: string;
  formName: string | null;
  unmappedCount: number;
}

/** A mapped question is no longer on the form. */
export interface LeadSourceProblem {
  code: string;
  questionKeys: string[];
}

/** A connected source as `GET /sources` answers it. */
export interface LeadSource {
  id: string;
  platform: string;
  name: string;
  status: LeadSourceStatus;
  pageId: string | null;
  pageName: string | null;
  formsMode: string | null;
  needsMapping: LeadFormNotice[];
  /** `{formId | "*": {questionKey: fieldKey}}`. */
  fieldMap: Record<string, Record<string, string>>;
  lastLeadAt: string | null;
  createdAt: string;
  /** Who signed in at the platform, when it says so. */
  accountEmail?: string | null;
  /** Set until the question is mapped again or back on the form. */
  problem?: LeadSourceProblem | null;
  /** Leads of the last 7 days, when the host can count them. */
  leads7d?: number;
}

export type LeadFieldType = 'name' | 'phone' | 'email' | 'notes' | 'text';

/** One of the product's own lead fields. */
export interface LeadField {
  key: string;
  label: string;
  type: LeadFieldType;
}

export interface LeadFieldList {
  data: LeadField[];
  /** No list was saved and the defaults apply. */
  isDefault: boolean;
}

export interface LeadFormQuestion {
  key: string;
  label: string;
  type: string;
}

export interface LeadFormQuestions {
  formId: string;
  formName: string | null;
  data: LeadFormQuestion[];
}

export interface LeadFormItem {
  id: string;
  name: string | null;
  status: string | null;
  createdAt: string | null;
}

export interface LeadFormList {
  formsMode: string;
  formIds: string[];
  tosAccepted: boolean | null;
  data: LeadFormItem[];
}

export type LeadEvent = 'lead.created' | 'lead.updated' | 'source.updated';

export interface LeadReceiverItem {
  id: string;
  url: string;
  events: LeadEvent[];
  createdAt: string;
  lastSuccessAt: string | null;
}

/** `secret` is answered once. */
export interface LeadReceiverCreated extends LeadReceiverItem {
  secret: string;
}

// ---- How the screens reach the service --------------------------------------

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
  /** Answers the signing secret once. */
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

/** Plain functions: the screens pass them around without the object. */
export interface LeadCaptureAdapter {
  listSources(query: SourceQuery): Promise<{ data: LeadSource[]; total: number }>;
  allSources(): Promise<LeadSource[]>;
  disconnect(sourceId: string): Promise<void>;
  createConnectSession(input: ConnectInput & { returnOrigin: string }): Promise<{ url: string }>;
  listForms(sourceId: string): Promise<LeadFormList>;
  formQuestions(sourceId: string, formId: string): Promise<LeadFormQuestions>;
  saveFieldMap(sourceId: string, formId: string, map: Record<string, string | null>): Promise<LeadSource>;
  getFields(): Promise<LeadFieldList>;
  /** `[]` = back to the defaults. */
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

export interface KeyAdapterOptions {
  /** Where the host forwards the lead capture routes, e.g. `/api/lead-capture`. */
  basePath: string;
  /** Extra headers per call (a host session header, never the key). */
  headers?: HeadersInit | (() => HeadersInit | Promise<HeadersInit>);
  fetch?: typeof fetch;
  /** The shared service's leads address, for `LeadDelivery`. */
  leadsUrl?: string;
}

export function createKeyAdapter(options: KeyAdapterOptions): LeadCaptureAdapter;

/** Thrown by the key adapter: the service's own code and message. */
export class LeadCaptureError extends Error {
  constructor(message: string, status: number, code: string | null);
  readonly status: number;
  readonly code: string | null;
}

// ---- Screens ----------------------------------------------------------------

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

/** The host's own kind of source, listed beside the shared service's. */
export interface HostSourceKind {
  key: string;
  /** Shown as the Channel, in the filter and in the Create choice. */
  label: string;
  icon?: ComponentType<{ className?: string }>;
  list(): Promise<HostSource[]>;
  create: { render(ctx: { done(): void; cancel(): void }): ReactNode } | { open(): void };
  onOpen?(id: string): void;
  actions?: Array<{ key: string; label: string; needsManage?: boolean; run(id: string): Promise<void> | void }>;
}

export interface LeadSourcesProps extends LeadCaptureProps {
  /** Give a stable array (module level or `useMemo`). */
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

export function LeadSources(props: LeadSourcesProps): JSX.Element;
export function LeadFields(props: LeadFieldsProps): JSX.Element;
export function LeadDelivery(props: LeadCaptureProps): JSX.Element;
/** The leads the service sent, with their delivery state and "Send again". */
export function LeadDeliveries(props: LeadCaptureProps): JSX.Element;

/** The hosted setup page in a popup, for a host's own Connect button. */
export function useLeadConnect(
  adapter: LeadCaptureAdapter,
  onFinished: (result: ConnectResult) => void,
  /** Shown when the setup could not be opened and the service gave no reason. */
  failedText?: string,
): { open: (input?: ConnectInput) => Promise<void>; opening: boolean; error: string | null };

/** Every word the screens say, by key; `{name}` marks are filled in. */
export interface LeadCaptureMessages {
  /** "You don't have access to this page." */
  noAccess: string;
  /** 'Try again' */
  tryAgain: string;
  /** 'Cancel' */
  cancel: string;
  /** 'Close' */
  close: string;
  /** 'Done' */
  done: string;
  /** 'Next' */
  next: string;
  /** 'Add' */
  add: string;
  /** 'Create' */
  create: string;
  /** 'Remove' */
  remove: string;
  /** 'Status' */
  status: string;
  /** 'Sources' */
  sourcesTitle: string;
  /** 'Search sources' */
  searchSources: string;
  /** 'Channel' */
  channel: string;
  /** 'Source' */
  source: string;
  /** 'Account' */
  account: string;
  /** 'Unmapped forms' */
  unmappedForms: string;
  /** 'Leads (7 days)' */
  leads7d: string;
  /** 'Last lead' */
  lastLead: string;
  /** 'Reconnect' */
  reconnect: string;
  /** 'New key' */
  newKey: string;
  /** 'Map fields' */
  mapFields: string;
  /** 'Disconnect' */
  disconnect: string;
  /** 'Import earlier answers' */
  importExisting: string;
  /** 'Earlier answers are on their way.' */
  importStarted: string;
  /** 'Question removed' */
  questionRemoved: string;
  /** 'Switched off' */
  readingOff: string;
  /** 'Connect a channel' */
  connectChannel: string;
  /** 'Could not open the setup. Try again.' */
  openSetupFailed: string;
  /** 'That did not work. Try again.' */
  actionFailed: string;
  /** 'Could not load {label}.' */
  hostSourcesFailed: string;
  /** 'Draft' */
  statusDraft: string;
  /** 'Waiting for test' */
  statusWaiting: string;
  /** 'Live' */
  statusLive: string;
  /** 'Reconnect' */
  statusReconnect: string;
  /** 'Disconnected' */
  statusDisconnected: string;
  /** 'Fields' */
  fieldsTitle: string;
  /** 'Lead fields' */
  leadFields: string;
  /** 'Use defaults' */
  useDefaults: string;
  /** 'Save fields' */
  saveFields: string;
  /** 'Key' */
  key: string;
  /** 'Label' */
  label: string;
  /** 'Type' */
  type: string;
  /** 'Line {n} actions' */
  lineActions: string;
  /** 'Move up' */
  moveUp: string;
  /** 'Move down' */
  moveDown: string;
  /** 'Add field' */
  addField: string;
  /** 'Lead fields saved.' */
  fieldsSaved: string;
  /** 'Could not save the lead fields. Please try again.' */
  fieldsSaveFailed: string;
  /** 'Could not load the lead fields.' */
  fieldsLoadFailed: string;
  /** 'Lead fields set to the defaults.' */
  fieldsReset: string;
  /** 'Setting default fields' */
  fieldsResetting: string;
  /** 'Could not set the default fields.' */
  fieldsResetFailed: string;
  /** 'Use letters, digits or _, starting with a letter.' */
  fieldKeyInvalid: string;
  /** 'This key is already used.' */
  fieldKeyUsed: string;
  /** 'Name' */
  fieldTypeName: string;
  /** 'Phone' */
  fieldTypePhone: string;
  /** 'Email' */
  fieldTypeEmail: string;
  /** 'Lead notes' */
  fieldTypeNotes: string;
  /** 'Text' */
  fieldTypeText: string;
  /** 'Form maps' */
  formMaps: string;
  /** 'Search forms…' */
  searchForms: string;
  /** 'Page' */
  page: string;
  /** 'Form' */
  form: string;
  /** 'Mapped questions' */
  mappedQuestions: string;
  /** 'Answers in notes' */
  answersInNotes: string;
  /** 'Needs mapping' */
  needsMapping: string;
  /** 'Mapped' */
  mapped: string;
  /** 'Add form' */
  addForm: string;
  /** 'No Facebook Page is connected yet.' */
  noPage: string;
  /** 'This Page has no Instant Forms.' */
  noForms: string;
  /** "Could not load the Page's forms." */
  formsLoadFailed: string;
  /** 'Map fields: {name}' */
  mapFieldsOf: string;
  /** 'This form has no questions.' */
  noQuestions: string;
  /** 'Question' */
  question: string;
  /** 'Lead field' */
  leadField: string;
  /** 'Save map' */
  saveMap: string;
  /** 'Field map saved.' */
  mapSaved: string;
  /** 'Could not save the field map. Please try again.' */
  mapSaveFailed: string;
  /** 'Could not load the form questions.' */
  questionsLoadFailed: string;
  /** 'Could not load the lead sources.' */
  sourcesLoadFailed: string;
  /** 'Delivery' */
  deliveryTitle: string;
  /** 'Push to my system' */
  pushMode: string;
  /** 'Pull only' */
  pullMode: string;
  /** 'Leads are now pull only.' */
  nowPullOnly: string;
  /** 'Switch to pull only?' */
  pullTitle: string;
  /** '1 receiver will be removed. New leads will no longer be pushed to it.' */
  pullTextOne: string;
  /** '{count} receivers will be removed. New leads will no longer be pushed to them.' */
  pullTextMany: string;
  /** 'Remove receivers' */
  removeReceivers: string;
  /** 'Could not remove the receivers. Please try again.' */
  receiversRemoveFailed: string;
  /** 'Could not load the receivers.' */
  receiversLoadFailed: string;
  /** 'Search receivers…' */
  searchReceivers: string;
  /** 'URL' */
  url: string;
  /** 'Events' */
  events: string;
  /** 'Added' */
  added: string;
  /** 'Last delivered' */
  lastDelivered: string;
  /** 'Send test push' */
  sendTestPush: string;
  /** 'Test push sent.' */
  testPushSent: string;
  /** 'Could not send the test push. Please try again.' */
  testPushFailed: string;
  /** 'Add receiver' */
  addReceiver: string;
  /** 'Receiver added' */
  receiverAdded: string;
  /** 'Could not add the receiver. Please try again.' */
  receiverAddFailed: string;
  /** 'Signing secret' */
  signingSecret: string;
  /** 'New lead' */
  eventLeadCreated: string;
  /** 'Lead updated' */
  eventLeadUpdated: string;
  /** 'Source updated' */
  eventSourceUpdated: string;
  /** 'Leads address' */
  leadsAddress: string;
  /** 'Copy leads address' */
  copyLeadsAddress: string;
  /** 'Delivered leads' */
  deliveredTitle: string;
  /** 'Search leads' */
  searchLeads: string;
  /** 'Received' */
  received: string;
  /** 'Last sent' */
  lastSent: string;
  /** 'Reason' */
  reason: string;
  /** 'Test lead' */
  testLead: string;
  /** 'Yes' */
  yes: string;
  /** 'No' */
  no: string;
  /** 'Sending' */
  deliverySending: string;
  /** 'Retrying' */
  deliveryRetrying: string;
  /** 'Delivered' */
  deliveryDelivered: string;
  /** 'Failed' */
  deliveryFailed: string;
  /** 'Not sent' */
  deliveryNotSent: string;
  /** 'Send again' */
  sendAgain: string;
  /** 'Lead sent again.' */
  leadSentAgain: string;
  /** 'Could not send the lead again.' */
  sendAgainFailed: string;
}
