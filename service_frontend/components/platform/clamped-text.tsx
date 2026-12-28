'use client';

import { useCallback, useEffect, useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { cn } from '@/lib/utils';

/**
 * Line-clamped text that ALWAYS offers the full content when it actually
 * truncates (house rule: truncation must never hide text with no way to read
 * it): on hover, on focus, and on a tap where there is no hover. Detects real
 * overflow - short text renders plain, no tooltip noise.
 */
export interface ClampedTextProps {
  text: string;
  /** Tailwind line-clamp count (default 3). */
  lines?: 1 | 2 | 3 | 4;
  className?: string;
}

const CLAMP: Record<number, string> = {
  // One line = a sideways cut with "...": in a one-line table cell the text
  // overflows to the right, which a vertical line-clamp never shows (crew
  // pass 70e96f2b).
  1: 'truncate',
  2: 'line-clamp-2 break-words',
  3: 'line-clamp-3 break-words',
  4: 'line-clamp-4 break-words',
};

/** A tap in here already does something of its own. */
const TAP_TAKEN = 'a, button, label, [role="option"], [role="menuitem"], [role="tab"]';

export function ClampedText({ text, lines = 3, className }: ClampedTextProps) {
  // A callback ref, not useRef: once the text truncates the <p> remounts inside
  // the tooltip trigger, and the observer must follow the NEW node (a detached
  // one measures 0 and would switch the tooltip back off).
  const [el, setEl] = useState<HTMLParagraphElement | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [open, setOpen] = useState(false);
  // The finger's press closes an open text first; its click must not open it again.
  const press = useRef({ touch: false, wasOpen: false });

  const measure = useCallback(() => {
    if (!el) return;
    const cut = el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
    setTruncated(cut);
    if (!cut) setOpen(false); // else it would open by itself at the next cut
  }, [el]);

  // Re-measure on text / clamp changes and on every resize of the mounted node.
  useEffect(() => {
    if (!el) return;
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [el, measure, text, lines]);

  const onPointerDown = (e: PointerEvent) => {
    press.current = { touch: e.pointerType === 'touch', wasOpen: open };
  };
  const onClick = (e: MouseEvent<HTMLElement>) => {
    if (!truncated || !press.current.touch || e.currentTarget.closest(TAP_TAKEN)) return;
    e.preventDefault(); // else the tooltip trigger closes on this click
    setOpen(!press.current.wasOpen);
  };

  const paragraph = (
    // A table settles its column widths after mount without resizing the text
    // box itself, so the overflow is re-checked on hover too, the moment the
    // full text is wanted (crew pass 70e96f2b).
    <p
      ref={setEl}
      onPointerEnter={measure}
      onPointerDown={onPointerDown}
      onClick={onClick}
      className={cn(CLAMP[lines], className)}
    >
      {text}
    </p>
  );

  if (!truncated) return paragraph;

  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild>{paragraph}</TooltipTrigger>
      <TooltipContent side="bottom" align="start" className="max-w-xs whitespace-pre-wrap break-words">
        {text}
      </TooltipContent>
    </Tooltip>
  );
}
