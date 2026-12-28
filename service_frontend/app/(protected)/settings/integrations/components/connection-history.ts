import { integrationService } from '@/services/integration-service';
import type { ConnectionHistoryItem } from '@/types/integration';
import type { HistoryEntry } from '@/types/record-history';
import type { ListQuery, ListResult } from '@/types/resource';

const ACTIONS: Record<ConnectionHistoryItem['action'], string> = {
  connected: 'Connected',
  changed: 'Changed',
  set_active: 'Set as active',
  disconnected: 'Disconnected',
};

export const HISTORY_ACTIONS = Object.entries(ACTIONS).map(([value, label]) => ({ value, label }));

/** "Changed Client secret, Offer Google Forms": the names, never a value. */
export function connectionHistoryEntry(item: ConnectionHistoryItem): HistoryEntry {
  return {
    id: item.id,
    at: item.at,
    who: item.who,
    onBehalfOf: null,
    action: [ACTIONS[item.action] ?? item.action, item.fields.join(', ')].filter(Boolean).join(' '),
    from: null,
    to: null,
  };
}

export async function connectionHistoryPage(connectionId: string, query: ListQuery): Promise<ListResult<HistoryEntry>> {
  const res = await integrationService.history(connectionId, query);
  return { ...res, data: res.data.map(connectionHistoryEntry) };
}
