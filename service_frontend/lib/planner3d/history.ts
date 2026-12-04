/** Undo for the planner: a capped stack of whole-design snapshots (designs are small). */
export const HISTORY_LIMIT = 50;

export interface History<T> {
  past: T[];
  present: T;
}

export function startHistory<T>(present: T): History<T> {
  return { past: [], present };
}

/** Record a change; a change equal to the present (same object) records nothing. */
export function record<T>(history: History<T>, next: T): History<T> {
  if (next === history.present) return history;
  const past = [...history.past, history.present].slice(-HISTORY_LIMIT);
  return { past, present: next };
}

export function undo<T>(history: History<T>): History<T> {
  if (history.past.length === 0) return history;
  const past = history.past.slice(0, -1);
  return { past, present: history.past[history.past.length - 1] };
}

export function canUndo<T>(history: History<T>): boolean {
  return history.past.length > 0;
}
