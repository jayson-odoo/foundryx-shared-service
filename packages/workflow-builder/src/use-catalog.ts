import { useEffect, useState } from 'react';
import { setNodeCatalog } from '@/lib/workflow-catalog';
import { useBuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import { mapCatalog } from './catalog';
import type { MappedCatalog, WorkflowBuilderAdapter } from './types';

export type CatalogState =
  | { status: 'loading' }
  | { status: 'error' }
  | { status: 'ready'; catalog: MappedCatalog };

/** Loads `GET /workflows/catalog` once and makes it the catalog every builder
 * component reads. Components render only after it is in place. */
export function useServerCatalog(): CatalogState {
  const adapter = useBuilderAdapter() as unknown as WorkflowBuilderAdapter;
  const [state, setState] = useState<CatalogState>({ status: 'loading' });
  useEffect(() => {
    let cancelled = false;
    adapter
      .catalog()
      .then((server) => {
        if (cancelled) return;
        const catalog = mapCatalog(server);
        setNodeCatalog(catalog.entries);
        setState({ status: 'ready', catalog });
      })
      .catch(() => {
        if (!cancelled) setState({ status: 'error' });
      });
    return () => {
      cancelled = true;
      setNodeCatalog(null);
    };
  }, [adapter]);
  return state;
}
