/** A saved AutoCount connection that refusing unlisted servers would stop. */
export interface NotListedServer {
  connectionId: string;
  connectionName: string;
  workspace: string;
  /** The companies that read through it; empty = not in use. */
  companies: string[];
  /** As it would stand on the list, e.g. `sql.example.test:1433`. */
  server: string;
  /** `not_found` = the name does not resolve right now; `not_a_server` = not one
   *  plain name or address. Only `internal` can be allowed. */
  reason: 'internal' | 'not_found' | 'not_a_server';
  inUse: boolean;
}
