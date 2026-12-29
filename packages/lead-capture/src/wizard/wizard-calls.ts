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
} from '../types/lead-capture-wizard';

/** The server calls of the hosted setup page; every one after `redeem` carries
 * the scoped wizard token. */
export interface WizardCalls {
  redeem(secret: string): Promise<WizardSessionGrant>;
  context(token: string): Promise<WizardContext>;
  login(token: string, code: string, redirectUri?: string): Promise<WizardPage[]>;
  pages(token: string): Promise<WizardPage[]>;
  connect(token: string, pageId: string): Promise<WizardSource>;
  /** Google Ads: this session's source with its URL + a key (again = a new key). */
  googleSource(token: string): Promise<WizardGuidedSource>;
  /** Google sign-in (plan 68): exchange the code; the accounts the person can reach. */
  googleLogin(token: string, code: string, redirectUri?: string): Promise<WizardPage[]>;
  googleForms(token: string, accountId: string): Promise<WizardPage[]>;
  googleConnect(token: string, accountId: string, formIds: string[]): Promise<WizardGoogleConnect>;
  /** Google Forms: exchange the code; the server keeps the sign-in. */
  googleFormsLogin(token: string, code: string, redirectUri?: string): Promise<void>;
  googleFormsPicker(token: string): Promise<WizardGoogleFormsPicker>;
  googleFormsConnect(token: string, formId: string): Promise<WizardSource>;
  source(token: string, sourceId: string): Promise<WizardSource>;
  forms(token: string, sourceId: string): Promise<WizardFormList>;
  saveForms(token: string, sourceId: string, formsMode: 'all' | 'pick', formIds: string[]): Promise<WizardSource>;
  fields(token: string): Promise<WizardConsumerField[]>;
  questions(token: string, sourceId: string, formId: string): Promise<WizardQuestionList>;
  saveFieldMap(token: string, sourceId: string, formId: string, map: Record<string, string | null>): Promise<WizardSource>;
  sendTestLead(token: string, sourceId: string, formId: string): Promise<void>;
  /** The newest test lead stored for the source (ids + time only). */
  lastTestLead(token: string, sourceId: string): Promise<WizardTestLead>;
  finish(token: string): Promise<WizardDone>;
}
