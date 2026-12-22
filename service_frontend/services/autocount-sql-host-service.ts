/**
 * Servers inside our network that are not on the list (platform operators
 * only). The interface IS the backend contract
 * (`modules/autocount/routers/sql_hosts.py`, prefix `/autocount/sql-hosts`).
 */
import type { NotListedServer } from '@/types/autocount-sql-host';
import { realAutocountSqlHostService } from './autocount-sql-host-service.real';

export interface AutocountSqlHostService {
  notListed(): Promise<NotListedServer[]>;
  /** Puts the connection's saved server on the list; refused when it is no
   *  longer the `server` that was shown. */
  allow(connectionId: string, server: string): Promise<void>;
}

export const autocountSqlHostService: AutocountSqlHostService =
  realAutocountSqlHostService;
