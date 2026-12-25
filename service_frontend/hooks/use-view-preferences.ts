'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import type {
  ColumnOrderState,
  ColumnSizingState,
  OnChangeFn,
  Updater,
  VisibilityState,
} from '@tanstack/react-table';
import type { SortState, ViewPreferences } from '@/types/resource';
import { useMediaQuery } from '@/hooks/use-media-query';
import { preferencesService } from '@/services/preferences-service';

/** Where the grid keeps its first column in view (`max-sm`, data-grid-table.tsx). */
const PHONE_QUERY = '(max-width: 639px)';

export interface UseViewPreferencesResult {
  isLoaded: boolean;
  columnOrder: ColumnOrderState;
  columnVisibility: VisibilityState;
  /** This screen's widths: a phone and a wider screen each keep their own. */
  columnSizing: ColumnSizingState;
  isPhone: boolean;
  /** The sort this user left, once loaded. */
  sort: SortState | null;
  setColumnOrder: OnChangeFn<ColumnOrderState>;
  setColumnVisibility: OnChangeFn<VisibilityState>;
  setColumnSizing: OnChangeFn<ColumnSizingState>;
  setSort: (sort: SortState | null) => void;
}

interface Kept {
  order: ColumnOrderState;
  visibility: VisibilityState;
  widths: ColumnSizingState;
  phoneWidths: ColumnSizingState;
  sort: SortState | null;
}

const NOTHING: Kept = { order: [], visibility: {}, widths: {}, phoneWidths: {}, sort: null };

function applyUpdater<T>(updater: Updater<T>, prev: T): T {
  return typeof updater === 'function' ? (updater as (old: T) => T)(prev) : updater;
}

/**
 * Loads + persists what a user keeps per list (column order / visibility /
 * width, and the sort) for a `viewKey`, returning controlled state for TanStack
 * Table. Saves are debounced. Persistence goes through `preferences-service`
 * (backend user_view_preferences).
 */
export function useViewPreferences(viewKey: string): UseViewPreferencesResult {
  const [isLoaded, setIsLoaded] = useState(false);
  const [kept, setKept] = useState<Kept>(NOTHING);
  const phone = useMediaQuery(PHONE_QUERY);
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Load once on mount.
  useEffect(() => {
    let active = true;
    preferencesService.get(viewKey).then((prefs) => {
      if (!active) return;
      if (prefs) {
        setKept({
          order: prefs.order ?? [],
          visibility: Object.fromEntries((prefs.hidden ?? []).map((id) => [id, false])),
          widths: prefs.widths ?? {},
          phoneWidths: prefs.phoneWidths ?? {},
          sort: prefs.sort ?? null,
        });
      }
      setIsLoaded(true);
    });
    return () => {
      active = false;
    };
  }, [viewKey]);

  // Debounced persist on any change (after initial load).
  const persist = useCallback(
    (next: Kept) => {
      if (saveTimer.current) clearTimeout(saveTimer.current);
      saveTimer.current = setTimeout(() => {
        const prefs: ViewPreferences = {
          order: next.order,
          widths: next.widths,
          hidden: Object.entries(next.visibility)
            .filter(([, visible]) => visible === false)
            .map(([id]) => id),
          phoneWidths: next.phoneWidths,
          sort: next.sort,
        };
        void preferencesService.save(viewKey, prefs);
      }, 400);
    },
    [viewKey],
  );

  const change = useCallback(
    <K extends keyof Kept>(key: K, updater: Updater<Kept[K]>) =>
      setKept((prev) => {
        const next = { ...prev, [key]: applyUpdater(updater, prev[key]) };
        if (isLoaded) persist(next);
        return next;
      }),
    [isLoaded, persist],
  );

  const widthsKey = phone ? 'phoneWidths' : 'widths';
  const setColumnOrder = useCallback<OnChangeFn<ColumnOrderState>>((u) => change('order', u), [change]);
  const setColumnVisibility = useCallback<OnChangeFn<VisibilityState>>((u) => change('visibility', u), [change]);
  const setColumnSizing = useCallback<OnChangeFn<ColumnSizingState>>((u) => change(widthsKey, u), [change, widthsKey]);
  const setSort = useCallback((sort: SortState | null) => change('sort', sort), [change]);

  return {
    isLoaded,
    columnOrder: kept.order,
    columnVisibility: kept.visibility,
    columnSizing: kept[widthsKey],
    isPhone: phone,
    sort: kept.sort,
    setColumnOrder,
    setColumnVisibility,
    setColumnSizing,
    setSort,
  };
}
