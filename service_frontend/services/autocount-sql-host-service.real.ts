import type { NotListedServer } from '@/types/autocount-sql-host';
import { apiFetch } from '@/lib/api-client';
import type { AutocountSqlHostService } from './autocount-sql-host-service';

const BASE = '/autocount/sql-hosts/not-listed';

export const realAutocountSqlHostService: AutocountSqlHostService = {
  notListed() {
    return apiFetch<NotListedServer[]>(BASE);
  },
  async allow(connectionId, server) {
    await apiFetch<void>(`${BASE}/${encodeURIComponent(connectionId)}/allow`, {
      method: 'POST',
      body: JSON.stringify({ server }),
    });
  },
};
