/**
 * Hosted Lead Capture wizard service boundary (plan 64 L-C). The hosted page
 * has NO NextAuth session: `redeem` swaps the URL secret for a scoped wizard
 * token, every other call carries it as a Bearer. Real backend only - the
 * simulated Facebook flow (no Meta app on the server) is the backend's own
 * dev path, not a frontend mock.
 */
import { publicFetch } from '@/lib/api-client';
import type {
  WizardConsumerField,
  WizardContext,
  WizardDone,
  WizardFormList,
  WizardGoogleConnect,
  WizardGoogleFormsPicker,
  WizardGuidedSource,
  WizardPage,
  WizardQuestionList,
  WizardSessionGrant,
  WizardSource,
  WizardTestLead,
} from '@foundryx/lead-capture/types/lead-capture-wizard';
import type { WizardCalls } from '@foundryx/lead-capture/wizard/wizard-calls';

const BASE = '/public/lead-capture';

function auth(token: string, init: RequestInit = {}): RequestInit {
  const headers = new Headers(init.headers);
  headers.set('Authorization', `Bearer ${token}`);
  return { ...init, headers };
}

function json(method: string, body: unknown): RequestInit {
  return { method, body: JSON.stringify(body) };
}

export const leadCaptureWizardService: WizardCalls = {
  redeem: (secret) => publicFetch<WizardSessionGrant>(`${BASE}/connect/redeem`, json('POST', { token: secret })),
  context: (token) => publicFetch<WizardContext>(`${BASE}/wizard/context`, auth(token)),
  login: async (token, code, redirectUri) =>
    (
      await publicFetch<{ data: WizardPage[] }>(
        `${BASE}/wizard/facebook/login`,
        auth(token, json('POST', { code, redirectUri: redirectUri ?? null })),
      )
    ).data,
  pages: async (token) =>
    (await publicFetch<{ data: WizardPage[] }>(`${BASE}/wizard/facebook/pages`, auth(token))).data,
  connect: (token, pageId) =>
    publicFetch<WizardSource>(`${BASE}/wizard/facebook/connect`, auth(token, json('POST', { pageId }))),
  googleSource: (token) =>
    publicFetch<WizardGuidedSource>(`${BASE}/wizard/google/source`, auth(token, json('POST', {}))),
  googleLogin: async (token, code, redirectUri) =>
    (
      await publicFetch<{ data: WizardPage[] }>(
        `${BASE}/wizard/google/login`,
        auth(token, json('POST', { code, redirectUri: redirectUri ?? null })),
      )
    ).data,
  googleForms: async (token, accountId) =>
    (
      await publicFetch<{ data: WizardPage[] }>(
        `${BASE}/wizard/google/accounts/${encodeURIComponent(accountId)}/forms`,
        auth(token),
      )
    ).data,
  googleConnect: (token, accountId, formIds) =>
    publicFetch<WizardGoogleConnect>(`${BASE}/wizard/google/connect`, auth(token, json('POST', { accountId, formIds }))),
  googleFormsLogin: (token, code, redirectUri) =>
    publicFetch<void>(
      `${BASE}/wizard/google-forms/login`,
      auth(token, json('POST', { code, redirectUri: redirectUri ?? null })),
    ),
  googleFormsPicker: (token) =>
    publicFetch<WizardGoogleFormsPicker>(`${BASE}/wizard/google-forms/picker`, auth(token, { method: 'POST' })),
  googleFormsConnect: (token, formId) =>
    publicFetch<WizardSource>(`${BASE}/wizard/google-forms/connect`, auth(token, json('POST', { formId }))),
  source: (token, sourceId) =>
    publicFetch<WizardSource>(`${BASE}/wizard/sources/${encodeURIComponent(sourceId)}`, auth(token)),
  forms: (token, sourceId) =>
    publicFetch<WizardFormList>(`${BASE}/wizard/sources/${encodeURIComponent(sourceId)}/forms`, auth(token)),
  saveForms: (token, sourceId, formsMode, formIds) =>
    publicFetch<WizardSource>(
      `${BASE}/wizard/sources/${encodeURIComponent(sourceId)}/forms`,
      auth(token, json('PUT', { formsMode, formIds })),
    ),
  fields: async (token) =>
    (await publicFetch<{ data: WizardConsumerField[] }>(`${BASE}/wizard/fields`, auth(token))).data,
  questions: (token, sourceId, formId) =>
    publicFetch<WizardQuestionList>(
      `${BASE}/wizard/sources/${encodeURIComponent(sourceId)}/forms/${encodeURIComponent(formId)}/questions`,
      auth(token),
    ),
  saveFieldMap: (token, sourceId, formId, map) =>
    publicFetch<WizardSource>(
      `${BASE}/wizard/sources/${encodeURIComponent(sourceId)}/field-map`,
      auth(token, json('PUT', { formId, map })),
    ),
  sendTestLead: async (token, sourceId, formId) => {
    await publicFetch(
      `${BASE}/wizard/sources/${encodeURIComponent(sourceId)}/test-lead`,
      auth(token, json('POST', { formId })),
    );
  },
  lastTestLead: (token, sourceId) =>
    publicFetch<WizardTestLead>(`${BASE}/wizard/sources/${encodeURIComponent(sourceId)}/test-lead`, auth(token)),
  finish: (token) => publicFetch<WizardDone>(`${BASE}/wizard/finish`, auth(token, json('POST', {}))),
};
