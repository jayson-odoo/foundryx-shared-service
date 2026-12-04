'use client';

import { ClampedText } from '@/components/platform/clamped-text';
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { priceText } from '@/lib/planner3d/money';
import type { PlannerProduct } from '@/types/planner3d-public';

export interface SwapDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  current: PlannerProduct;
  options: PlannerProduct[];
  onPick: (product: PlannerProduct) => void;
}

/** Quick pick: another product of the same category, placed where the current one stands. */
export function SwapDialog({ open, onOpenChange, current, options, onPick }: SwapDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>{current.categoryName}</DialogTitle>
        </DialogHeader>
        <DialogBody className="flex max-h-[60dvh] flex-col gap-2 overflow-y-auto">
          {options.length === 0 && <p className="text-sm text-muted-foreground">No other products in this category</p>}
          {options.map((p) => (
            <Button
              key={p.code}
              variant="outline"
              size="lg"
              className="h-auto justify-between gap-3 py-3 text-start"
              onClick={() => onPick(p)}
            >
              <ClampedText text={p.name} lines={1} className="min-w-0" />
              <span className="shrink-0 tabular-nums text-muted-foreground">{priceText(p.listPrice, p.currency)}</span>
            </Button>
          ))}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
