import { createTransport, SharedServiceError, type TransportOptions } from '@foundryx/shared-service-client';
import { LeadCaptureError } from './lib/errors';
import { pageSources } from './sources/source-rows';
import type { LeadCaptureAdapter, LeadSource } from './types';
import type { LeadFieldList, LeadFormList, LeadFormQuestions, LeadReceiverCreated, LeadReceiverItem } from './types/lead-capture';

export interface KeyAdapterOptions extends TransportOptions {
  /** The shared service's leads address, shown on Delivery to a pull-only
   * product. Without it the adapter has no receiver calls. */
  leadsUrl?: string;
}

/**
 * The adapter for a host that forwards the shared service's lead capture
 * routes: `<basePath>/sources` goes to `/api/v1/lead-capture/sources` with the
 * organisation's key, added by the host's server. The package never holds it.
 */
export function createKeyAdapter({ leadsUrl, ...options }: KeyAdapterOptions): LeadCaptureAdapter {
  const transport = createTransport(options);

  async function call<T>(method: string, route: string, body?: unknown): Promise<T> {
    try {
      return await transport.request<T>(method, route, { body });
    } catch (err) {
      if (!(err instanceof SharedServiceError)) throw err;
      const error = (err.body as { error?: { code?: unknown; message?: unknown } } | undefined)?.error;
      throw new LeadCaptureError(
        typeof error?.message === 'string' && error.message ? error.message : 'Something went wrong. Try again.',
        err.status,
        typeof error?.code === 'string' ? error.code : null,
      );
    }
  }

  const source = (id: string, rest = '') => `/sources/${encodeURIComponent(id)}${rest}`;
  const allSources = async () => (await call<{ data: LeadSource[] }>('GET', '/sources')).data;

  return {
    allSources,
    listSources: async (query) => pageSources(await allSources(), query),
    disconnect: (id) => call<void>('DELETE', source(id)),
    createConnectSession: ({ sourceId, ...rest }) =>
      call<{ url: string }>('POST', '/connect-sessions', { ...rest, sourceId: sourceId ?? null }),
    importExisting: async (id) => {
      await call('POST', source(id, '/import-existing'));
    },
    channels: async () => (await call<{ data: { key: string }[] }>('GET', '/channels')).data.map((c) => c.key),
    listForms: (id) => call<LeadFormList>('GET', source(id, '/forms')),
    formQuestions: (id, formId) =>
      call<LeadFormQuestions>('GET', source(id, `/forms/${encodeURIComponent(formId)}/questions`)),
    saveFieldMap: (id, formId, map) => call<LeadSource>('PUT', source(id, '/field-map'), { formId, map }),
    getFields: () => call<LeadFieldList>('GET', '/fields'),
    saveFields: (fields) => call<LeadFieldList>('PUT', '/fields', fields),
    receivers: leadsUrl
      ? {
          pullUrl: leadsUrl,
          list: async () => (await call<{ data: LeadReceiverItem[] }>('GET', '/webhooks')).data,
          create: (url, events) => call<LeadReceiverCreated>('POST', '/webhooks', { url, events }),
          sendTest: async (id) => {
            await call('POST', `/webhooks/${encodeURIComponent(id)}/test`);
          },
          remove: async (ids) => {
            for (const id of ids) {
              try {
                await call('DELETE', `/webhooks/${encodeURIComponent(id)}`);
              } catch (err) {
                // Already removed: the goal holds.
                if (!(err instanceof LeadCaptureError && err.status === 404)) throw err;
              }
            }
          },
        }
      : undefined,
  };
}
