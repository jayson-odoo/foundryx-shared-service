'use client';

/**
 * The branch picker's slot in the Foundryx UIUX top bar (FX-18). A page that
 * has branches (a contacts list's workspaces) registers the picker; the top
 * bar shows it. Same one-store shape as the page actions: the most recent
 * registration wins, and the page keeps nothing in its own header.
 */
import { useEffect, useRef, useSyncExternalStore } from 'react';
import { SearchSelect } from '@/components/platform/search-select';
import { cn } from '@/lib/utils';

export interface FxBranchPickerSpec {
  /** Names the picker for screen readers and the caption ("Workspace"). */
  label: string;
  value: string | null;
  options: { label: string; value: string }[];
  onChange: (value: string) => void;
}

interface Entry {
  key: number;
  spec: FxBranchPickerSpec;
}

let entries: Entry[] = [];
let seq = 0;
let snapshot: FxBranchPickerSpec | null = null;
const listeners = new Set<() => void>();

function publish(): void {
  snapshot = entries.length ? entries[entries.length - 1].spec : null;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useBranchPicker(): FxBranchPickerSpec | null {
  return useSyncExternalStore(
    subscribe,
    () => snapshot,
    () => null,
  );
}

/** Puts `spec` in the top bar while the caller is mounted; null gives it up. */
export function useRegisterBranchPicker(spec: FxBranchPickerSpec | null): void {
  const ref = useRef(0);
  if (ref.current === 0) {
    seq += 1;
    ref.current = seq;
  }
  const key = ref.current;
  useEffect(() => {
    entries = entries.filter((entry) => entry.key !== key);
    if (spec) entries = [...entries, { key, spec }];
    publish();
  }, [key, spec]);
  useEffect(
    () => () => {
      entries = entries.filter((entry) => entry.key !== key);
      publish();
    },
    [key],
  );
}

export function resetBranchPickerForTests(): void {
  entries = [];
  publish();
}

export function FxBranchPicker({ className }: { className?: string }) {
  const spec = useBranchPicker();
  if (!spec) return null;
  return (
    <div data-fx-branch-picker="" className={cn('flex min-w-0 items-center gap-2', className)}>
      <span className="text-xs font-semibold text-(--fx-ink-3) max-lg:hidden">{spec.label}</span>
      <SearchSelect
        ariaLabel={spec.label}
        className="w-48 max-sm:w-28"
        value={spec.value ?? undefined}
        onChange={spec.onChange}
        options={spec.options}
      />
    </div>
  );
}
