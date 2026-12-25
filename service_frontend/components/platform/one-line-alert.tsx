'use client';

import { useEffect, useState, type ComponentProps, type ReactNode } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { Alert, AlertIcon, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { COARSE_HIT_TARGET_CLASS } from '@/components/ui/primitive-classes';
import { cn } from '@/lib/utils';

export interface OneLineAlertProps extends Omit<ComponentProps<typeof Alert>, 'children' | 'icon'> {
  icon: ReactNode;
  text: string;
  /** The part of `text` that stays readable while the rest is cut. */
  keep?: string;
  action?: ReactNode;
}

/**
 * A page banner that takes ONE row (owner rule W7). A text that does not fit
 * is cut, with a control that opens the whole of it; a text that fits has no
 * control.
 */
export function OneLineAlert({ icon, text, keep, action, className, ...props }: OneLineAlertProps) {
  const [row, setRow] = useState<HTMLSpanElement | null>(null);
  const [cut, setCut] = useState(false);
  const [open, setOpen] = useState(false);

  // Only the collapsed row can say whether it fits, so `cut` keeps its last
  // answer while the text is open.
  useEffect(() => {
    if (!row) return;
    const measure = () =>
      setCut(
        Array.from(row.children).some(
          (part) => part.scrollWidth > part.clientWidth + 1,
        ),
      );
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(row);
    return () => observer.disconnect();
  }, [row, text, keep]);

  const at = keep ? text.indexOf(keep) : -1;
  const before = at > 0 ? text.slice(0, at) : '';
  const after = at >= 0 && keep ? text.slice(at + keep.length) : text;
  // A cut part drops the spaces at its ends, so the kept part carries them.
  const kept = `${/\s$/.test(before) ? ' ' : ''}${keep}${/^\s/.test(after) ? ' ' : ''}`;

  return (
    <Alert className={cn(!open && 'items-center', className)} {...props}>
      <AlertIcon>{icon}</AlertIcon>
      <AlertTitle className={cn('flex min-w-0 gap-2', open ? 'items-start' : 'items-center')}>
        {open ? (
          <span className="min-w-0 flex-1 break-words">{text}</span>
        ) : (
          <span ref={setRow} className="flex min-w-0 flex-1 whitespace-pre">
            {before && <span className="min-w-0 truncate">{before.trimEnd()}</span>}
            {at >= 0 && <span className="shrink-0">{kept}</span>}
            {/* Takes only what is left, so the words in front are cut last. */}
            {after && <span className="min-w-0 flex-1 truncate">{after.trimStart()}</span>}
          </span>
        )}
        {action}
        {(cut || open) && (
          <Button
            type="button"
            variant="ghost"
            mode="icon"
            size="sm"
            className={cn('shrink-0', COARSE_HIT_TARGET_CLASS)}
            aria-expanded={open}
            aria-label={open ? 'Show less' : 'Show more'}
            onClick={() => setOpen((now) => !now)}
          >
            {open ? <ChevronUp /> : <ChevronDown />}
          </Button>
        )}
      </AlertTitle>
    </Alert>
  );
}
