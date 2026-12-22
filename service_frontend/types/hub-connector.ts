/**
 * Hub Connector types - the wire shapes of `/hub-connector/*` (staff routes of
 * the `hub_connector` module). A hub is a partner platform that shows our stock
 * availability to its own customer companies.
 */

export interface Option {
  code: string;
  name: string;
}

export interface Hub {
  id: string;
  name: string;
  code: string;
  callbackUrl: string | null;
  exposePrice: boolean;
  active: boolean;
  /** Pass CRM events to this hub (OFF by default). */
  sendEvents: boolean;
  /** Send this hub's winners to the CRM (OFF by default). */
  sendWins: boolean;
  customerCount: number;
  lastSuccessAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface HubCustomer {
  id: string;
  hubId: string;
  customerCode: string;
  customerName: string;
  locationCodes: string[];
  brandCodes: string[];
  locations: Option[];
  brands: Option[];
  active: boolean;
  updatedAt: string;
}

export type HubDeliveryStatus = 'PENDING' | 'SUCCESS' | 'FAILED';

export interface HubDelivery {
  id: string;
  event: string;
  customerCode: string;
  customerName: string | null;
  /** The CRM event code of an `event.changed` delivery. */
  eventCode: string | null;
  status: HubDeliveryStatus;
  attempt: number;
  lastCode: number | null;
  lastError: string | null;
  createdAt: string;
  lastAttemptAt: string | null;
}

export interface ApiKey {
  id: string;
  name: string;
  masked: string;
  createdAt: string;
  lastUsedAt: string | null;
  revokedAt: string | null;
}

/** Create answer - the full key, shown ONCE. */
export interface ApiKeyCreated extends ApiKey {
  key: string;
}

export interface Page<T> {
  data: T[];
  total: number;
  page?: number;
  pageSize?: number;
}

/**
 * One row of the hub-facing view, v1 nested blocks (snake_case: it is the hub
 * contract). `price` only while the hub's Show price is on.
 */
export interface PreviewItem {
  code: string;
  name: string;
  brand: string;
  stock: { in_stock: boolean };
  incoming: { has_incoming: boolean };
  price?: { list_price: string; currency: string | null };
}

export interface CustomerPreview {
  items: PreviewItem[];
}

export interface HubCreateInput {
  name: string;
  code: string;
  callbackUrl: string;
}

export interface HubCreated {
  hub: Hub;
  signingSecret: string;
}

export interface HubUpdateInput {
  name?: string;
  callbackUrl?: string;
  exposePrice?: boolean;
  active?: boolean;
  sendEvents?: boolean;
  sendWins?: boolean;
}

export interface HubCustomerCreateInput {
  customerCode: string;
  customerName: string;
  locationCodes: string[];
  brandCodes: string[];
}

export interface HubCustomerUpdateInput {
  customerName?: string;
  locationCodes?: string[];
  brandCodes?: string[];
  active?: boolean;
}

export type OptionKind = 'locations' | 'brands';

/** One scheduled background task of the Hub Connector. */
export interface ScheduledTask {
  key: string;
  name: string;
  schedule: string;
  lastRunAt: string | null;
  lastError: string | null;
}

/** State of the CRM stock feed sync. */
export interface SyncState {
  configured: boolean;
  lastRunAt: string | null;
  lastSuccessAt: string | null;
  lastError: string | null;
  products: number;
  queued: number;
  lastFullAt?: string | null;
  running?: boolean;
  /** Minutes between scheduled runs (1-1440, default 10). */
  intervalMinutes: number;
}

export type WinStatus = 'won' | 'paid' | 'lapsed' | 'cancelled';
export type WinSendStatus = 'HELD' | 'PENDING' | 'SENT' | 'FAILED';

/** One winner a hub reported, as staff see it: never the winner's name or phone. */
export interface HubWin {
  id: string;
  eventCode: string;
  orderRef: string;
  productCode: string;
  qty: string;
  price: string;
  status: WinStatus;
  sendStatus: WinSendStatus;
  attempt: number;
  lastError: string | null;
  lastAttemptAt: string | null;
  sentAt: string | null;
  createdAt: string;
}

export interface WinSendResult {
  sent: number;
  skipped: number;
  failed: number;
}
