/** Vitest double; the shipped binding is `.real`. */
import type { NotListedServer } from '@/types/autocount-sql-host';
import type { AutocountSqlHostService } from './autocount-sql-host-service';

export const MOCK_NOT_LISTED: NotListedServer[] = [
  {
    connectionId: 'conn-1',
    connectionName: 'Main books',
    workspace: 'Example Trading',
    companies: ['Example Trading HQ'],
    server: '10.20.30.40:1433',
    reason: 'internal',
    inUse: true,
  },
  {
    connectionId: 'conn-2',
    connectionName: 'Old books',
    workspace: 'Sample Foods',
    companies: [],
    server: 'sql.example.test:1433',
    reason: 'not_found',
    inUse: false,
  },
];

export function createMockAutocountSqlHostService(
  seed: NotListedServer[] = MOCK_NOT_LISTED,
): AutocountSqlHostService {
  let rows = [...seed];
  return {
    notListed: async () => [...rows],
    allow: async (connectionId) => {
      const server = rows.find((r) => r.connectionId === connectionId)?.server;
      rows = rows.filter((r) => r.server !== server);
    },
  };
}
