import type { ReactNode } from 'react';
import type { LeadCaptureAccess, LeadCaptureAdapter } from './types';

export interface ShellProps {
  adapter?: LeadCaptureAdapter;
  access: LeadCaptureAccess;
  language?: string;
  timeZone?: string;
  className?: string;
  children: ReactNode;
}

/** Inside this repository's own app the page around a screen already gives the
 * styles, session, dates and notices, so nothing is added. The published build
 * swaps this file for `host/shell.tsx` (`scripts/seams.mjs`). */
export function Shell({ children }: ShellProps) {
  return <>{children}</>;
}
