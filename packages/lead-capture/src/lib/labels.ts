import type { StatusRegistry } from '@/components/platform/status-badge';
import type { LeadCaptureMessages } from '../messages';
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
