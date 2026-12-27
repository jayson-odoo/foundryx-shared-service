/**
 * Hosted Lead Capture connect wizard wire types (plan 64 L-C). Mirror of
 * `service_backend/modules/lead_capture/schemas.py` (Wizard*, FacebookPage*,
 * SourceItem, FormList, FormQuestionList, ConsumerFieldList).
 */

export type LeadSourceStatus = 'DRAFT' | 'WAITING_FOR_TEST' | 'LIVE' | 'NEEDS_RECONNECT' | 'DISCONNECTED';

export interface WizardFormNotice {
  formId: string;
  formName: string | null;
  unmappedCount: number;
}

export interface SourceProblem {
  code: string;
  questionKeys: string[];
}

export interface WizardSource {
  id: string;
  platform: string;
  name: string;
  status: LeadSourceStatus;
  pageId: string | null;
  pageName: string | null;
  formsMode: string | null;
  formIds: string[];
  needsMapping: WizardFormNotice[];
  fieldMap: Record<string, Record<string, string>>;
  lastLeadAt: string | null;
  createdAt: string;
  /** Who signed in at the platform, when it says so. */
  accountEmail?: string | null;
  /** Set while a mapped question is no longer on the form. */
  problem?: SourceProblem | null;
}

export interface WizardSessionGrant {
  accessToken: string;
  expiresAt: string;
  returnOrigin: string | null;
  sourceId: string | null;
}

export interface WizardChannel {
  key: string;
  label: string;
  setup: 'automatic' | 'guided';
}

export interface WizardLoginConfig {
  available: boolean;
  simulated: boolean;
  appId: string | null;
  configId: string | null;
  graphVersion: string;
  scopes: string[];
}

/** Google sign-in (plan 68); `simulated` = no Google client on the server. */
export interface WizardGoogleLoginConfig {
  available: boolean;
  simulated: boolean;
  clientId: string | null;
  scopes: string[];
}

/** What Google's picker needs, asked for each time it opens. Practice mode:
 * only `forms`, to choose from here. */
export interface WizardGoogleFormsPicker {
  accessToken: string | null;
  pickerApiKey: string | null;
  projectNumber: string | null;
  forms: WizardPage[];
}

export interface WizardGoogleFormResult {
  id: string;
  name: string;
  ok: boolean;
  message: string | null;
}

export interface WizardGoogleConnect {
  source: WizardSource;
  forms: WizardGoogleFormResult[];
}

export interface WizardContext {
  branding: { name: string; logoUrl: string | null };
  channels: WizardChannel[];
  login: WizardLoginConfig;
  googleLogin: WizardGoogleLoginConfig;
  googleFormsLogin?: WizardGoogleLoginConfig;
  /** The channel the opener asked for. */
  channel?: string | null;
  /** `forms`: the page ends once the Page, account or form is chosen. */
  stopAfter?: string | null;
  returnOrigin: string | null;
  source: WizardSource | null;
}

export interface WizardPage {
  id: string;
  name: string;
}

export interface WizardForm {
  id: string;
  name: string | null;
  status: string | null;
  createdAt: string | null;
}

export interface WizardFormList {
  formsMode: string;
  formIds: string[];
  tosAccepted: boolean | null;
  data: WizardForm[];
}

export interface WizardQuestion {
  key: string;
  label: string;
  type: string;
}

export interface WizardQuestionList {
  formId: string;
  formName: string | null;
  data: WizardQuestion[];
}

export interface WizardConsumerField {
  key: string;
  label: string;
  type: string;
}

export interface WizardTestLead {
  leadId: string | null;
  receivedAt: string | null;
  /** The form the test lead came from (Google: the Fields step maps it). */
  formId?: string | null;
}

/** A Google Ads source's inbound URL + key (card 68a); the key is shown only here. */
export interface WizardGuidedSource {
  source: WizardSource;
  url: string;
  key: string;
}

export interface WizardDone {
  source: WizardSource;
  connectedBy: string | null;
  connectedAt: string | null;
  testLeadAt: string | null;
  testLeadFormName: string | null;
  waitingForRealLead: boolean;
  /** Google sign-in (plan 68): the Google account that signed in. */
  signedInAs?: string | null;
}

/** postMessage contract to the opener (AC-64-08). */
export type LeadCaptureMessage =
  | { type: 'lead-capture:done'; sourceId: string }
  | { type: 'lead-capture:closed'; sourceId?: string };
