'use client';

import { useMemo, useState } from 'react';
import { Search } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ClampedText } from '@/components/platform/clamped-text';
import { priceText } from '@/lib/planner3d/money';
import { cn } from '@/lib/utils';
import type { PlannerCategory, PlannerProduct } from '@/types/planner3d-public';

export interface ProductRailProps {
  products: PlannerProduct[];
  categories: Pick<PlannerCategory, 'code' | 'name'>[];
  onPlace: (product: PlannerProduct) => void;
}

const ALL = '';

/** Products by category with a search by name and code; tap one to place it in the room. */
export function ProductRail({ products, categories, onPlace }: ProductRailProps) {
  const [category, setCategory] = useState(ALL);
  const [query, setQuery] = useState('');

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return products.filter(
      (p) =>
        (category === ALL || p.categoryCode === category) &&
        (!needle || p.name.toLowerCase().includes(needle) || p.code.toLowerCase().includes(needle)),
    );
  }, [products, category, query]);

  if (products.length === 0) {
    return <p className="p-4 text-sm text-muted-foreground">No products yet</p>;
  }

  return (
    <div className="flex min-h-0 flex-col gap-3 p-3">
      <div className="relative">
        <Search className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          aria-label="Search products"
          placeholder="Search products"
          className="h-11 ps-9"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      {categories.length > 1 && (
        <div className="-mx-3 flex gap-2 overflow-x-auto px-3 pb-1" role="group" aria-label="Categories">
          {[{ code: ALL, name: 'All' }, ...categories].map((c) => (
            <Button
              key={c.code || 'all'}
              variant={category === c.code ? 'secondary' : 'outline'}
              size="lg"
              className="h-10 shrink-0 rounded-full"
              aria-pressed={category === c.code}
              onClick={() => setCategory(c.code)}
            >
              {c.name}
            </Button>
          ))}
        </div>
      )}
      {shown.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">No products found</p>
      ) : (
        <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-2">
          {shown.map((p) => (
            <li key={p.code}>
              <Button
                variant="outline"
                size="lg"
                className={cn('h-auto w-full flex-col items-stretch gap-2 p-2 text-start whitespace-normal')}
                onClick={() => onPlace(p)}
                aria-label={`Add ${p.name}`}
              >
                {p.thumbnailUrl ? (
                  // eslint-disable-next-line @next/next/no-img-element -- signed catalogue thumbnail, expires in an hour
                  <img src={p.thumbnailUrl} alt="" className="aspect-square w-full rounded-md bg-muted object-contain" loading="lazy" />
                ) : null}
                <ClampedText text={p.name} lines={2} className="text-sm font-medium" />
                <span className="text-xs tabular-nums text-muted-foreground">{priceText(p.listPrice, p.currency)}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
