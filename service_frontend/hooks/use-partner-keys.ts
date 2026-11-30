'use client';

import { useCallback, useEffect, useState } from 'react';
import type {
  CreatePartnerKeyInput,
  MintPartnerKeyResult,
  PartnerKey,
} from '@/types/omnichannel';
import { partnerKeysService } from '@/services/partner-keys-service';

export interface UsePartnerKeysResult {
  /** null until the first load answers. */
  keys: PartnerKey[] | null;
  /** Bumps on every load, so a list over `keys` knows to re-read them. */
  version: number;
  error: string | null;
  mint: (input: CreatePartnerKeyInput) => Promise<MintPartnerKeyResult>;
  setReturnOrigins: (id: string, origins: string[]) => Promise<void>;
  revoke: (id: string) => Promise<void>;
}

/** The tenant's partner keys - list + mint/edit origins/revoke, each write
 * followed by a full reload (small, tenant-scoped set). The plaintext of a new
 * key is only ever in `mint`'s return value; it is never held here. */
export function usePartnerKeys(): UsePartnerKeysResult {
  const [data, setData] = useState<{
    keys: PartnerKey[] | null;
    version: number;
  }>({ keys: null, version: 0 });
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const keys = await partnerKeysService.list();
      setData((d) => ({ keys, version: d.version + 1 }));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load partner keys.');
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const mint = useCallback(
    async (input: CreatePartnerKeyInput) => {
      const result = await partnerKeysService.mint(input);
      // Not awaited: the one-time key must show even if the reload is slow.
      void refresh();
      return result;
    },
    [refresh],
  );

  const setReturnOrigins = useCallback(
    async (id: string, origins: string[]) => {
      await partnerKeysService.setReturnOrigins(id, origins);
      await refresh();
    },
    [refresh],
  );

  const revoke = useCallback(
    async (id: string) => {
      await partnerKeysService.revoke(id);
      await refresh();
    },
    [refresh],
  );

  return { ...data, error, mint, setReturnOrigins, revoke };
}
