/**
 * Hub Connector service - the boundary the Hub Connector screens talk to. The
 * barrel binds the REAL api-client implementation; the in-memory mock
 * (`hub-connector-service.mock.ts`) stays for tests and a dev toggle. Every
 * call is the signed-in company's own data (the backend scopes by the JWT).
 */
import type { HistoryEntry } from '@/types/record-history';
import type {
  ApiKey,
  ApiKeyCreated,
  CustomerPreview,
  Hub,
  HubCreateInput,
  HubCreated,
  HubCustomer,
  HubCustomerCreateInput,
  HubCustomerUpdateInput,
  HubDelivery,
  HubDeliveryStatus,
  HubUpdateInput,
  HubWin,
  Option,
  OptionKind,
  Page,
  ScheduledTask,
  SyncState,
  WinSendResult,
} from '@/types/hub-connector';
import type { ListQuery } from '@/types/resource';
import { realHubConnectorService } from './hub-connector-service.real';

export interface HubConnectorService {
  listHubs(query: ListQuery): Promise<Page<Hub>>;
  /** Returns the signing secret ONCE. */
  createHub(input: HubCreateInput): Promise<HubCreated>;
  getHub(id: string): Promise<Hub>;
  updateHub(id: string, input: HubUpdateInput): Promise<Hub>;
  deleteHub(id: string): Promise<void>;
  /** Returns the new signing secret ONCE. */
  rotateSecret(id: string): Promise<{ signingSecret: string }>;
  /** Queue every customer's full view again. */
  resync(id: string): Promise<{ queued: number }>;

  listCustomers(hubId: string, query: ListQuery): Promise<Page<HubCustomer>>;
  createCustomer(hubId: string, input: HubCustomerCreateInput): Promise<HubCustomer>;
  updateCustomer(hubId: string, customerId: string, input: HubCustomerUpdateInput): Promise<HubCustomer>;
  deleteCustomer(hubId: string, customerId: string): Promise<void>;
  previewCustomer(hubId: string, customerId: string): Promise<CustomerPreview>;

  listDeliveries(hubId: string, query: ListQuery, statuses?: HubDeliveryStatus[]): Promise<Page<HubDelivery>>;
  redeliver(deliveryId: string): Promise<void>;

  /** Winners the hub reported (never a name or phone). */
  listWins(hubId: string, query: ListQuery): Promise<Page<HubWin>>;
  /** Send chosen held or failed winners to the CRM now. */
  sendWins(hubId: string, ids: string[]): Promise<WinSendResult>;

  listOptions(kind: OptionKind, search?: string): Promise<Option[]>;

  /** Read-API keys of one hub. */
  listKeys(hubId: string): Promise<ApiKey[]>;
  /** Returns the full key ONCE. */
  createKey(hubId: string, name: string): Promise<ApiKeyCreated>;
  revokeKey(hubId: string, id: string): Promise<void>;

  /** The hub's History tab. */
  hubHistory(hubId: string): Promise<HistoryEntry[]>;

  listScheduledTasks(): Promise<ScheduledTask[]>;
  /** Runs one task now; answers the refreshed list. */
  runScheduledTask(key: string): Promise<ScheduledTask[]>;

  getSync(): Promise<SyncState>;
  /** Runs one sync now; rejects (409) when no feed is configured. */
  syncNow(): Promise<SyncState>;
  /** Saves the minutes between scheduled runs (1-1440); rejects (422) outside. */
  setSyncInterval(minutes: number): Promise<SyncState>;
}

export const hubConnectorService: HubConnectorService = realHubConnectorService;
