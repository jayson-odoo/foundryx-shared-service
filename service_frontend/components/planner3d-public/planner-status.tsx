'use client';

import { Button } from '@/components/ui/button';

export interface PlannerStatusProps {
  kind: 'loading' | 'notFound' | 'error';
  onRetry?: () => void;
}

/** Every load ends in content, not found, or an error with Try again (never a spinner forever). */
export function PlannerStatus({ kind, onRetry }: PlannerStatusProps) {
  if (kind === 'loading') {
    return (
      <div className="flex min-h-dvh items-center justify-center p-6" role="status" aria-live="polite">
        <div className="h-48 w-full max-w-md animate-pulse rounded-lg bg-muted" />
        <span className="sr-only">Loading</span>
      </div>
    );
  }
  return (
    <div className="flex min-h-dvh flex-col items-center justify-center gap-4 p-6 text-center">
      <h1 className="text-lg font-semibold">
        {kind === 'notFound' ? 'This page is not available' : 'The planner could not load'}
      </h1>
      {kind === 'error' && onRetry && (
        <Button variant="primary" size="lg" className="h-12" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  );
}
