'use client';

import { CircleCheck } from 'lucide-react';
import { ClampedText } from '@/components/platform/clamped-text';
import { priceText, totalText } from '@/lib/planner3d/money';
import type { RoomLine } from '@/lib/planner3d/save';
import { cn } from '@/lib/utils';

export interface PricedListProps {
  lines: RoomLine[];
  /** A green tick on each product row (render after Save, S5: the products stay unchanged). */
  ticked?: boolean;
}

/** The saved design's priced list (read only): one line per product, quantity, line price, Total. */
export function PricedList({ lines, ticked = false }: PricedListProps) {
  if (lines.length === 0) return null;
  const total = totalText(
    lines.flatMap((l) => Array.from({ length: l.quantity }, () => ({ amount: l.amount, currency: l.currency }))),
  );
  return (
    <section aria-label="Priced list" className="flex flex-col">
      <ul className="flex flex-col">
        {lines.map((line) => (
          <li
            key={line.code}
            className={cn('flex h-10 items-center justify-between gap-3 px-2 text-sm', !line.available && 'text-destructive')}
          >
            {ticked && <CircleCheck aria-hidden="true" className="size-4 shrink-0 text-success" />}
            <ClampedText text={line.name} lines={1} className="min-w-0 flex-1" />
            <span className="w-8 shrink-0 text-end tabular-nums">{line.quantity}</span>
            <span className="w-28 shrink-0 text-end tabular-nums">
              {priceText(line.amount === null ? null : (Number(line.amount) * line.quantity).toFixed(2), line.currency)}
            </span>
          </li>
        ))}
      </ul>
      <div className="flex justify-between border-t border-border px-2 pt-2 text-sm font-semibold">
        <span>Total</span>
        <span className="tabular-nums">{total}</span>
      </div>
    </section>
  );
}
