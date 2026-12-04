'use client';

import { ClampedText } from '@/components/platform/clamped-text';
import { useMemo } from 'react';
import { Button } from '@/components/ui/button';
import { priceText, totalText } from '@/lib/planner3d/money';
import { cn } from '@/lib/utils';
import type { Design } from '@/lib/planner3d/room';
import type { PlannerProduct } from '@/types/planner3d-public';

export interface RoomListProps {
  design: Design;
  byCode: Map<string, PlannerProduct>;
  selectedId: string | null;
  onSelect: (id: string) => void;
}

interface Line {
  code: string;
  name: string;
  quantity: number;
  firstId: string;
  amount: string | null;
  currency: string | null;
  available: boolean;
}

/** What is in the room, one line per product with its quantity, and the total of the priced lines. */
export function RoomList({ design, byCode, selectedId, onSelect }: RoomListProps) {
  const lines = useMemo(() => {
    const out = new Map<string, Line>();
    for (const item of design.items) {
      const product = byCode.get(item.code);
      const line = out.get(item.code);
      if (line) {
        line.quantity += 1;
        continue;
      }
      out.set(item.code, {
        code: item.code,
        name: product?.name ?? 'No longer available',
        quantity: 1,
        firstId: item.id,
        amount: product?.listPrice ?? null,
        currency: product?.currency ?? null,
        available: Boolean(product),
      });
    }
    return Array.from(out.values());
  }, [design.items, byCode]);

  if (lines.length === 0) return null;
  const selectedCode = design.items.find((i) => i.id === selectedId)?.code;
  const total = totalText(
    lines.flatMap((l) => Array.from({ length: l.quantity }, () => ({ amount: l.amount, currency: l.currency }))),
  );

  return (
    <section aria-label="In your room" className="border-t border-border p-3">
      <h2 className="mb-2 text-sm font-semibold">In your room</h2>
      <ul className="flex flex-col">
        {lines.map((line) => (
          <li key={line.code}>
            <Button
              variant="ghost"
              size="lg"
              className={cn(
                'h-11 w-full justify-between gap-3 px-2 text-start',
                line.code === selectedCode && 'bg-accent',
                !line.available && 'text-destructive',
              )}
              onClick={() => onSelect(line.firstId)}
            >
              <ClampedText text={line.name} lines={1} className="min-w-0 flex-1" />
              <span className="w-8 shrink-0 text-end tabular-nums">{line.quantity}</span>
              <span className="w-28 shrink-0 text-end tabular-nums">
                {priceText(line.amount === null ? null : (Number(line.amount) * line.quantity).toFixed(2), line.currency)}
              </span>
            </Button>
          </li>
        ))}
      </ul>
      <div className="flex justify-between px-2 pt-2 text-sm font-semibold">
        <span>Total</span>
        <span className="tabular-nums">{total}</span>
      </div>
    </section>
  );
}
