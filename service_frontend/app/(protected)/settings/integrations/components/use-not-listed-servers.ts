'use client';

import { useCallback, useEffect, useState } from 'react';
import { RECORD_ERROR_TOAST } from '@/lib/record-error-toast';
import { toast } from '@/lib/toast';
import { autocountSqlHostService } from '@/services/autocount-sql-host-service';
import type { NotListedServer } from '@/types/autocount-sql-host';

export interface NotListedServersState {
  /** null = still loading. */
  rows: NotListedServer[] | null;
  error: string | null;
  /** The connection whose Allow is running. */
  allowing: string | null;
  allow: (row: NotListedServer) => Promise<void>;
  reload: () => void;
}

export function useNotListedServers(onAllowed: (server: string) => void): NotListedServersState {
  const [rows, setRows] = useState<NotListedServer[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [allowing, setAllowing] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    let active = true;
    setError(null);
    autocountSqlHostService
      .notListed()
      .then((r) => active && setRows(r))
      .catch(() => {
        if (!active) return;
        setRows(null);
        setError('Could not load the connections.');
      });
    return () => {
      active = false;
    };
  }, [tick]);

  const allow = useCallback(
    async (row: NotListedServer) => {
      setAllowing(row.connectionId);
      try {
        await autocountSqlHostService.allow(row.connectionId, row.server);
        toast.dismiss(RECORD_ERROR_TOAST.id);
        toast.success(`${row.server} is on the list.`);
        onAllowed(row.server);
        reload();
      } catch (e) {
        toast.error(e instanceof Error ? e.message : 'Could not allow this server.', RECORD_ERROR_TOAST);
        reload();
      } finally {
        setAllowing(null);
      }
    },
    [onAllowed, reload],
  );

  return { rows, error, allowing, allow, reload };
}
