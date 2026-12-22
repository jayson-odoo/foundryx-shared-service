'use client';

import { useEffect, useState } from 'react';
import { appStoreService } from '@/services/app-store-service';

/**
 * Is `moduleName` ACTIVE for another tenant? Reads the same operator catalog
 * the Modules tab lists (`catalogForTenant`). False while loading, on error,
 * when not installed and when installed but turned off. Skipped (false) while
 * `enabled` is false, so callers without the operator key never call it.
 */
export function useTenantModuleActive(
  tenantId: string | undefined,
  moduleName: string,
  enabled: boolean,
): boolean {
  const [active, setActive] = useState(false);

  useEffect(() => {
    let live = true;
    setActive(false);
    if (!tenantId || !enabled) return;
    appStoreService
      .catalogForTenant(tenantId)
      .then((mods) => {
        if (live) setActive(mods.some((m) => m.name === moduleName && m.status === 'ACTIVE'));
      })
      .catch(() => {
        if (live) setActive(false);
      });
    return () => {
      live = false;
    };
  }, [tenantId, moduleName, enabled]);

  return active;
}
