import type { DeliveredLead, LeadField, LeadSource } from '../dist/index.js';

export const BASE = '/api/lead-capture';

export const SOURCE: LeadSource = {
  id: 'src-1',
  platform: 'facebook',
  name: 'Example Page',
  status: 'LIVE',
  pageId: '100',
  pageName: 'Example Page',
  formsMode: 'all',
  needsMapping: [{ formId: '200', formName: 'Brochure', unmappedCount: 1 }],
  fieldMap: {},
  lastLeadAt: '2026-11-04T08:00:00Z',
  createdAt: '2026-11-01T08:00:00Z',
};

export const LEAD: DeliveredLead = {
  id: 'lead-1',
  sourceId: 'src-1',
  sourceName: 'Example Page',
  platform: 'facebook',
  formId: '200',
  formName: 'Brochure',
  name: 'Example Person',
  email: 'lead@example.com',
  phone: '+15550100001',
  isTest: false,
  duplicateOf: null,
  receivedAt: '2026-11-15T05:12:00Z',
  deliveryStatus: 'FAILED',
  lastAttemptAt: '2026-11-16T13:48:00Z',
  lastError: 'The receiver answered 500.',
  canResend: true,
};

const FIELDS: LeadField[] = [
  { key: 'name', label: 'Name', type: 'name' },
  { key: 'notes', label: 'Lead notes', type: 'notes' },
];

export interface Call {
  method: string;
  url: string;
  body?: unknown;
  headers: Headers;
}

/** A fetch that answers the public routes the way a host's forwarding route
 * would, and records every call. */
export function serviceFetch(sources: LeadSource[] = [SOURCE], leads: DeliveredLead[] = [LEAD], channels?: string[]) {
  const calls: Call[] = [];
  const json = (body: unknown, status = 200) =>
    new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const impl = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body, headers: new Headers(init?.headers) });
    const route = `${method} ${url.slice(BASE.length)}`;
    if (route === 'GET /sources') return json({ data: sources });
    if (route === 'GET /channels' && channels) return json({ data: channels.map((key) => ({ key, label: key, setup: 'automatic' })) });
    if (route === 'DELETE /sources/src-1') return json(null, 204);
    if (route === 'POST /connect-sessions') return json({ url: 'https://setup.example.com/connect#s=once' }, 201);
    if (route === 'GET /fields') return json({ data: FIELDS, isDefault: false });
    if (route === 'PUT /fields') return json({ data: body, isDefault: false });
    if (route === 'GET /sources/src-1/forms')
      return json({ formsMode: 'all', formIds: [], tosAccepted: true, data: [{ id: '200', name: 'Brochure', status: 'ACTIVE', createdAt: null }] });
    if (route.startsWith('GET /delivered-leads?')) return json({ data: leads, total: leads.length });
    if (route === 'POST /delivered-leads/lead-1/send-again') {
      leads = leads.map((l) => ({ ...l, deliveryStatus: 'PENDING', lastError: null, canResend: false }));
      return json(leads[0]);
    }
    if (route === 'GET /webhooks') return json({ data: [] });
    return json({ error: { code: 'not_found', message: 'Nothing here.' } }, 404);
  };
  return { fetch: impl as typeof fetch, calls };
}
