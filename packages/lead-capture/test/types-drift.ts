// Typecheck-only: the published `types/index.d.ts` is written by hand, so this
// file fails `tsc` when it and the source types stop describing the same keys,
// or when the service's generated types no longer fit what the screens read.
import type { paths } from '../../shared-service-client/src/schema';
import type * as Src from '../src/index';
import type { LeadSource as PubSource } from '../types/index';
import type * as Pub from '../types/index';

type SameKeys<A, B> = [keyof A] extends [keyof B] ? ([keyof B] extends [keyof A] ? true : never) : never;
type Fits<From, To> = [From] extends [To] ? true : never;
type Same<A, B> = [A] extends [B] ? ([B] extends [A] ? true : never) : never;

const same: [
  Same<Src.LeadCaptureAdapter, Pub.LeadCaptureAdapter>,
  Same<Src.LeadReceiverCalls, Pub.LeadReceiverCalls>,
  Same<Src.DeliveredLeadCalls, Pub.DeliveredLeadCalls>,
  SameKeys<Src.LeadCaptureAdapter, Pub.LeadCaptureAdapter>,
  SameKeys<Src.LeadCaptureMessages, Pub.LeadCaptureMessages>,
  SameKeys<Src.LeadSourcesProps, Pub.LeadSourcesProps>,
  SameKeys<Src.LeadFieldsProps, Pub.LeadFieldsProps>,
  SameKeys<Src.LeadCaptureProps, Pub.LeadCaptureProps>,
  SameKeys<Src.HostSourceKind, Pub.HostSourceKind>,
  SameKeys<Src.HostSource, Pub.HostSource>,
  SameKeys<Src.KeyAdapterOptions, Pub.KeyAdapterOptions>,
  SameKeys<typeof Src, typeof Pub>,
] = [true, true, true, true, true, true, true, true, true, true, true, true];

const props: [
  Fits<Pub.LeadSourcesProps, Src.LeadSourcesProps>,
  Fits<Pub.LeadFieldsProps, Src.LeadFieldsProps>,
  Fits<Pub.KeyAdapterOptions, Src.KeyAdapterOptions>,
] = [true, true, true];

// ---- The wire ---------------------------------------------------------------
type Route = keyof paths & `/api/v1/lead-capture/${string}`;
type Answer<R extends Route, M extends 'get' | 'post' | 'put'> = paths[R] extends {
  [K in M]: { responses: infer A };
}
  ? A extends Record<200, { content: { 'application/json': infer B } }>
    ? B
    : A extends Record<201, { content: { 'application/json': infer B } }>
      ? B
      : never
  : never;
type Keys<A, B> = [keyof A] extends [keyof B] ? true : never;

const wire: [
  // Every key the screens read is one the service sends.
  Keys<Omit<PubSource, 'leads7d'>, Answer<'/api/v1/lead-capture/sources', 'get'>['data'][number]>,
  Keys<Pub.LeadFieldList, Answer<'/api/v1/lead-capture/fields', 'get'>>,
  Keys<Pub.LeadField, Answer<'/api/v1/lead-capture/fields', 'get'>['data'][number]>,
  Keys<Pub.LeadFormList, Answer<'/api/v1/lead-capture/sources/{source_id}/forms', 'get'>>,
  Keys<Pub.LeadFormQuestions, Answer<'/api/v1/lead-capture/sources/{source_id}/forms/{form_id}/questions', 'get'>>,
  Keys<Pub.LeadReceiverItem, Answer<'/api/v1/lead-capture/webhooks', 'get'>['data'][number]>,
  Keys<Pub.LeadReceiverCreated, Answer<'/api/v1/lead-capture/webhooks', 'post'>>,
  SameKeys<Pub.DeliveredLead, Answer<'/api/v1/lead-capture/delivered-leads', 'get'>['data'][number]>,
  Keys<Pub.DeliveredLead, Answer<'/api/v1/lead-capture/delivered-leads/{lead_id}/send-again', 'post'>>,
  Keys<{ url: string }, Answer<'/api/v1/lead-capture/connect-sessions', 'post'>>,
] = [true, true, true, true, true, true, true, true, true, true];

export { props, same, wire };
