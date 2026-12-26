import type { StatusRegistry } from '@/components/platform/status-badge';
import type { LeadCaptureMessages } from '../messages';
import { DELIVERY_STATUS_REGISTRY } from '../sources/source-status';
import type { DeliveredLeadStatus } from '../types';
import type { LeadEvent, LeadFieldType } from '../types/lead-capture';
import type { LeadSourceStatus } from '../types/lead-capture-wizard';

export const LEAD_EVENTS: readonly LeadEvent[] = ['lead.created', 'lead.updated', 'source.updated'];

/** Plain names for the receiver events. */
export function eventLabels(words: LeadCaptureMessages): Record<LeadEvent, string> {
  return {
    'lead.created': words.eventLeadCreated,
    'lead.updated': words.eventLeadUpdated,
    'source.updated': words.eventSourceUpdated,
  };
}

export function fieldTypeLabels(words: LeadCaptureMessages): Record<LeadFieldType, string> {
  return {
    name: words.fieldTypeName,
    phone: words.fieldTypePhone,
    email: words.fieldTypeEmail,
    notes: words.fieldTypeNotes,
    text: words.fieldTypeText,
  };
}

/** Delivery state pill, worst first as the filter lists it. */
export function deliveryStatuses(words: LeadCaptureMessages): StatusRegistry<DeliveredLeadStatus> {
  return {
    FAILED: { ...DELIVERY_STATUS_REGISTRY.FAILED, label: words.deliveryFailed },
    RETRYING: { label: words.deliveryRetrying, tone: 'warning' },
    PENDING: { ...DELIVERY_STATUS_REGISTRY.PENDING, label: words.deliverySending },
    SUCCESS: { ...DELIVERY_STATUS_REGISTRY.SUCCESS, label: words.deliveryDelivered },
    NONE: { label: words.deliveryNotSent, tone: 'secondary' },
  };
}

/** Source status pill (plan 64 section 4). */
export function sourceStatuses(words: LeadCaptureMessages): StatusRegistry<LeadSourceStatus> {
  return {
    DRAFT: { label: words.statusDraft, tone: 'secondary' },
    WAITING_FOR_TEST: { label: words.statusWaiting, tone: 'warning' },
    LIVE: { label: words.statusLive, tone: 'success' },
    NEEDS_RECONNECT: { label: words.statusReconnect, tone: 'destructive' },
    DISCONNECTED: { label: words.statusDisconnected, tone: 'secondary' },
  };
}
