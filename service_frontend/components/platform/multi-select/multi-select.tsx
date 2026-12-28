'use client';

import { useEffect, useState } from 'react';
import { Check, ChevronDown, X } from 'lucide-react';
import { cn } from '@/lib/utils';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { PRESSED_CLASS } from '@/components/ui/primitive-classes';
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from '@/components/ui/command';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover';
import { useFx } from '@/hooks/use-fx';
import { FxMultiSelect } from '@/components/fx/fields/fx-multi-select';

export interface MultiSelectOption {
  label: string;
  value: string;
}

export interface MultiSelectProps {
  options: MultiSelectOption[];
  value: string[];
  onChange: (value: string[]) => void;
  placeholder?: string;
  searchPlaceholder?: string;
  emptyText?: string;
  size?: 'sm' | 'md';
  className?: string;
  disabled?: boolean;
  /**
   * Called with the typed search text on every keystroke, IN ADDITION to the
   * built-in client-side filter over `options` - lets a caller drive a
   * server-searched/debounced options set (e.g. a large contact picker)
   * instead of forking a parallel multi-select component.
   */
  onQueryChange?: (query: string) => void;
  /**
   * Foundryx UIUX switch only (FX-19): the field's accessible name. Pass
   * `id` instead when a visible `<Label htmlFor>` names it. Ignored with
   * the switch off.
   */
  ariaLabel?: string;
  id?: string;
  /** Put `id` and `ariaLabel` on the trigger in the current look too. Off by default:
   * the switch-off parity pages keep their exact markup. */
  named?: boolean;
}

/**
 * Searchable dropdown multi-select with selected values shown as removable
 * pills. System-wide control for any "pick many from a growing list" field
 * (roles now; reused by future entities + the filter builder). Plan 02 review.
 */
export function MultiSelect(props: MultiSelectProps) {
  // Foundryx UIUX switch: the playbook dropdown while on; today's while off.
  return useFx() ? <FxMultiSelect {...props} /> : <MultiSelectLegacy {...props} />;
}

function MultiSelectLegacy({
  options,
  value,
  onChange,
  placeholder = 'Select…',
  searchPlaceholder = 'Search…',
  emptyText = 'No matches.',
  size = 'md',
  className,
  disabled = false,
  onQueryChange,
  ariaLabel,
  named = false,
  id,
}: MultiSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  // Clear the typed search whenever the popover closes (same reasoning as
  // SearchSelect: a programmatic close via a select doesn't fire
  // onOpenChange, so the next open's text would otherwise append to stale
  // query text).
  useEffect(() => {
    if (!open) setQuery('');
  }, [open]);

  const selected = options.filter((o) => value.includes(o.value));
  const toggle = (v: string) =>
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  const allSelected = options.length > 0 && value.length === options.length;

  return (
    // modal: inside a Sheet/Dialog the scroll lock otherwise swallows wheel
    // events - the option list wouldn't scroll (sprint-2/02 iteration).
    <Popover open={open} onOpenChange={setOpen} modal>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          size={size === 'sm' ? 'sm' : 'md'}
          role="combobox"
          id={named ? id : undefined}
          aria-label={named ? ariaLabel : undefined}
          aria-expanded={open}
          disabled={disabled}
          className={cn(
            'h-auto min-h-9 w-full justify-between gap-1 py-1.5',
            size === 'sm' && 'min-h-8',
            className,
          )}
        >
          <span className="flex flex-1 flex-wrap items-center gap-1">
            {selected.length === 0 ? (
              <span className="text-muted-foreground">{placeholder}</span>
            ) : (
              selected.map((o) => (
                <Badge
                  key={o.value}
                  variant="secondary"
                  appearance="light"
                  size="sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    toggle(o.value);
                  }}
                >
                  {o.label}
                  <X className="ms-0.5 size-3 opacity-60 hover:opacity-100" />
                </Badge>
              ))
            )}
          </span>
          <ChevronDown className="size-4 shrink-0 opacity-60" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        className="w-[--radix-popover-trigger-width] p-0"
        align="start"
      >
        {/* Post-approval nit N1: when a caller drives a server-searched
            options set (`onQueryChange`), cmdk's own fuzzy filter must NOT
            ALSO re-filter the page it just fetched - a server page of
            near-matches (or a page that doesn't contain the literal typed
            substring, e.g. debounce lag) would otherwise render empty even
            though the server search is correct. */}
        <Command shouldFilter={!onQueryChange}>
          <CommandInput
            placeholder={searchPlaceholder}
            value={query}
            onValueChange={(v) => {
              setQuery(v);
              onQueryChange?.(v);
            }}
          />
          <div className="flex items-center justify-between border-b border-border px-2 py-1.5">
            <span className="text-xs text-muted-foreground">
              {value.length} selected
            </span>
            <button
              type="button"
              className={cn(PRESSED_CLASS, 'text-xs font-medium text-primary hover:underline')}
              onClick={() =>
                onChange(allSelected ? [] : options.map((o) => o.value))
              }
            >
              {allSelected ? 'Clear all' : 'Select all'}
            </button>
          </div>
          <CommandList>
            <CommandEmpty>{emptyText}</CommandEmpty>
            <CommandGroup>
              {options.map((o) => {
                const on = value.includes(o.value);
                return (
                  <CommandItem
                    key={o.value}
                    value={o.label}
                    onSelect={() => toggle(o.value)}
                  >
                    <span
                      className={cn(
                        'flex size-4 items-center justify-center rounded-sm border border-border',
                        on &&
                          'bg-primary border-primary text-primary-foreground',
                      )}
                    >
                      {on && <Check className="size-3" />}
                    </span>
                    {o.label}
                  </CommandItem>
                );
              })}
            </CommandGroup>
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
