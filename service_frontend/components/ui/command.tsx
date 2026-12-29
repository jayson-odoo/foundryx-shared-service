'use client';

import React from 'react';
import { cn } from '@/lib/utils';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { type DialogProps } from '@radix-ui/react-dialog';
import { Command as CommandPrimitive } from 'cmdk';
import { Check, LucideIcon, Search } from 'lucide-react';

function Command({ className, ...props }: React.ComponentProps<typeof CommandPrimitive>) {
  return (
    <CommandPrimitive
      className={cn(
        'flex h-full w-full flex-col overflow-hidden rounded-md bg-popover text-popover-foreground',
        className,
      )}
      {...props}
    />
  );
}

type CommandDialogProps = DialogProps & {
  className?: string;
  /**
   * A command palette is the one surface the frequency table forbids
   * animating outright (AC-DLA-22, T3 fix round 1 finding 4/BLOCKER 2): it
   * is keyboard-initiated and opened tens-to-hundreds of times a day, so
   * motion is opt IN, never opt out - `motion={false}` is the default and a
   * caller has to explicitly pass `motion` (e.g. a genuine click-triggered
   * `CommandDialog`, which still wants the surface spring per the same
   * gate) to get the spring back.
   */
  motion?: boolean;
};

const CommandDialog = ({ children, className, motion = false, ...props }: CommandDialogProps) => {
  return (
    <Dialog {...props}>
      <DialogContent motion={motion} className={cn('overflow-hidden p-0 shadow-lg', className)}>
        <DialogTitle className="hidden" />
        <Command className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-muted-foreground [&_[cmdk-group]:not([hidden])_~[cmdk-group]]:pt-0 [&_[cmdk-group]]:px-2 [&_[cmdk-input-wrapper]_svg]:h-5 [&_[cmdk-input-wrapper]_svg]:w-5 [&_[cmdk-input]]:h-12 [&_[cmdk-item]]:px-2 [&_[cmdk-item]]:py-3 [&_[cmdk-item]_svg]:h-5 [&_[cmdk-item]_svg]:w-5">
          {children}
        </Command>
      </DialogContent>
    </Dialog>
  );
};

function CommandInput({ className, ...props }: React.ComponentProps<typeof CommandPrimitive.Input>) {
  // T6 fix round 1 item 8: cmdk filters its option list SYNCHRONOUSLY (it's
  // an already-loaded in-memory list, unlike ResourceList's server fetch),
  // so a settling-spinner swap here was pure flash with nothing behind it
  // to wait for - removed. `SearchSelect`/`MultiSelect` still debounce their
  // own `value` for the actual filter/query, just without a leading-icon
  // indicator (AC-DLA-54's leading icon stays `ListSearchInput`-only).
  // #534: the row shows keyboard focus (a 2px bottom line), never the input.
  // `--fx-link` exists only while the Foundryx switch is on, so one class
  // covers both looks; `!` beats the menu classes that colour the row.
  return (
    <div
      className="flex items-center border-border border-b px-3 has-focus-visible:border-b-(--fx-link,var(--primary))! has-focus-visible:shadow-[inset_0_-1px_0_var(--fx-link,var(--primary))]"
      cmdk-input-wrapper=""
      data-slot="command-input"
    >
      <Search className="me-2 h-4 w-4 shrink-0 opacity-50" />
      <div className="relative min-w-0 flex-1">
        <CommandPrimitive.Input
          className={cn(
            // `outline-hidden!`: the unlayered Foundryx focus rule would draw a
            // ring round the text. Touch sizes are fixed px, so the Foundryx
            // root scale cannot shrink them below 44 and 16; a minimum height also
            // holds under `CommandDialog`'s own input height.
            'peer flex h-8.5 w-full rounded-md bg-transparent py-1.5 text-sm outline-hidden! text-foreground placeholder:text-transparent! disabled:cursor-not-allowed disabled:opacity-50 pointer-coarse:min-h-[44px] pointer-coarse:text-touch',
            className,
          )}
          {...props}
        />
        {/* Chromium draws no ellipsis in a focused input, so this draws the
            placeholder. It is hidden from assistive technology and does not
            name the input. Forced colours repaints the input's own transparent
            placeholder, so this copy is hidden there. */}
        {props.placeholder && (
          <span
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 top-1/2 hidden -translate-y-1/2 truncate text-sm text-(--fx-ink-3,var(--muted-foreground)) peer-placeholder-shown:block peer-disabled:opacity-50 pointer-coarse:text-touch forced-colors:hidden!"
          >
            {props.placeholder}
          </span>
        )}
      </div>
    </div>
  );
}

function CommandList({ className, ...props }: React.ComponentProps<typeof CommandPrimitive.List>) {
  return (
    <CommandPrimitive.List
      data-slot="command-list"
      className={cn('max-h-[300px] overflow-y-auto overflow-x-hidden', className)}
      {...props}
    />
  );
}

function CommandEmpty({ ...props }: React.ComponentProps<typeof CommandPrimitive.Empty>) {
  return <CommandPrimitive.Empty data-slot="command-empty" className="py-6 text-center text-sm" {...props} />;
}

function CommandGroup({ className, ...props }: React.ComponentProps<typeof CommandPrimitive.Group>) {
  return (
    <CommandPrimitive.Group
      data-slot="command-group"
      className={cn(
        'overflow-hidden p-1.5 text-foreground [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-muted-foreground',
        className,
      )}
      {...props}
    />
  );
}

function CommandSeparator({ className, ...props }: React.ComponentProps<typeof CommandPrimitive.Separator>) {
  return (
    <CommandPrimitive.Separator
      data-slot="command-separator"
      className={cn('-mx-1.5 h-px bg-border', className)}
      {...props}
    />
  );
}

function CommandItem({ className, ...props }: React.ComponentProps<typeof CommandPrimitive.Item>) {
  return (
    <CommandPrimitive.Item
      data-slot="command-item"
      className={cn(
        // No press class (AC-DLA-09 fix round 1): keyboard-driven, 100+/day -
        // arrow keys move `data-[selected=true]` between siblings and any
        // pressed transition would read as motion on a keyboard action.
        'relative flex text-foreground cursor-default gap-2 select-none items-center rounded-sm px-2 py-1.5 text-sm outline-hidden data-[disabled=true]:pointer-events-none data-[selected=true]:bg-accent data-[disabled=true]:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0',
        className,
      )}
      {...props}
    />
  );
}

const CommandShortcut = ({ className, ...props }: React.HTMLAttributes<HTMLSpanElement>) => {
  return (
    <span
      data-slot="command-shortcut"
      className={cn('ms-auto text-xs tracking-widest text-muted-foreground', className)}
      {...props}
    />
  );
};

interface ButtonArrowProps extends React.SVGProps<SVGSVGElement> {
  icon?: LucideIcon; // Allows passing any Lucide icon
}

function CommandCheck({ icon: Icon = Check, className, ...props }: ButtonArrowProps) {
  return (
    <Icon
      data-slot="command-check"
      data-check="true"
      className={cn('size-4 ms-auto text-primary', className)}
      {...props}
    />
  );
}

export {
  Command,
  CommandCheck,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator,
  CommandShortcut,
};
