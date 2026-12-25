import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TooltipProvider } from '@/components/ui/tooltip';
import { ClampedText } from './clamped-text';

/** Crew pass 70e96f2b: a long name in a one-line table cell was clipped
 * mid-word with no "..." and no full text on hover - the overflow is
 * sideways, and the old measure only checked height. */
const wrap = (ui: React.ReactElement) =>
  render(<TooltipProvider>{ui}</TooltipProvider>);

describe('ClampedText', () => {
  afterEach(() => vi.restoreAllMocks());

  it('one line: ends in an ellipsis (truncate), not a vertical clamp', () => {
    wrap(<ClampedText text="A very long follower name" lines={1} />);
    const p = screen.getByText('A very long follower name');
    expect(p).toHaveClass('truncate');
    expect(p).not.toHaveClass('line-clamp-1');
  });

  it('one line: sideways overflow counts as truncated and offers the full text', async () => {
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(387);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(255);
    wrap(<ClampedText text="A very long follower name" lines={1} />);
    await act(async () => {});
    const p = screen.getByText('A very long follower name');
    // The tooltip trigger wraps it once it is known to be cut.
    expect(p).toHaveAttribute('data-state');
  });

  it('multi-line keeps the line clamp', () => {
    wrap(<ClampedText text="Two lines" lines={2} />);
    expect(screen.getByText('Two lines')).toHaveClass('line-clamp-2');
  });

  it('re-checks on hover: a cut that appears after mount still offers the full text', async () => {
    let width = 100;
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockImplementation(
      () => width,
    );
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(255);
    wrap(<ClampedText text="Name that becomes cut" lines={1} />);
    await act(async () => {});
    const p = screen.getByText('Name that becomes cut');
    expect(p).not.toHaveAttribute('data-state');
    width = 400; // the column narrowed without resizing the text box
    await act(async () => {
      fireEvent.pointerEnter(p);
    });
    expect(screen.getByText('Name that becomes cut')).toHaveAttribute(
      'data-state',
    );
  });
});

/** A detached element measures 0, like a real browser; a connected clamped one
 * overflows. Observer callbacks can be fired by hand. */
describe('ClampedText (resize observer)', () => {
  const callbacks: Array<() => void> = [];

  beforeEach(() => {
    callbacks.length = 0;
    vi.stubGlobal(
      'ResizeObserver',
      class {
        private cb: () => void;
        constructor(cb: () => void) {
          this.cb = cb;
        }
        observe() {
          callbacks.push(this.cb);
        }
        unobserve() {}
        disconnect() {
          const i = callbacks.indexOf(this.cb);
          if (i >= 0) callbacks.splice(i, 1);
        }
      },
    );
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(
      function (this: HTMLElement) {
        return this.isConnected ? 40 : 0;
      },
    );
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(
      function (this: HTMLElement) {
        return this.isConnected ? 13 : 0;
      },
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('stays a tooltip trigger after a resize once it truncates (no remount onto a detached element)', () => {
    render(
      <TooltipProvider>
        <ClampedText
          text="showroom-display-unit-cracked-front-glass.jpg"
          lines={1}
        />
      </TooltipProvider>,
    );
    act(() => {
      callbacks.slice().forEach((cb) => cb());
    });
    const p = screen.getByText('showroom-display-unit-cracked-front-glass.jpg');
    expect(p).toHaveAttribute('data-slot', 'tooltip-trigger');
  });

  it('short text is plain (no tooltip trigger)', () => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(13);
    render(
      <TooltipProvider>
        <ClampedText text="a.png" lines={1} />
      </TooltipProvider>,
    );
    expect(screen.getByText('a.png')).not.toHaveAttribute('data-slot');
  });

  it('several lines still clamp and wrap long words', () => {
    render(
      <TooltipProvider>
        <ClampedText text="Long title" lines={2} />
      </TooltipProvider>,
    );
    expect(screen.getByText('Long title').className).toContain('line-clamp-2');
    expect(screen.getByText('Long title').className).toContain('break-words');
  });
});

/** F957: a finger has no hover, so a tap shows what is cut. */
describe('ClampedText (touch)', () => {
  const FULL = 'Nightly reconcile of every connected book';
  const tap = (el: Element) => {
    fireEvent.pointerDown(el, { pointerType: 'touch' });
    fireEvent.pointerUp(el, { pointerType: 'touch' });
    fireEvent.click(el);
  };
  const cut = async (ui = <ClampedText text={FULL} lines={1} />) => {
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(387);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(120);
    wrap(ui);
    await act(async () => {});
    return document.querySelector('[data-slot=tooltip-trigger]')!;
  };
  afterEach(() => vi.restoreAllMocks());

  it('does not open by itself when a text that had room is cut again', async () => {
    const p = await cut();
    tap(p);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(FULL);
    const scroll = vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(100);
    await act(async () => void fireEvent.pointerEnter(screen.getByText(FULL, { selector: 'p' })));
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    scroll.mockReturnValue(387);
    await act(async () => void fireEvent.pointerEnter(screen.getByText(FULL, { selector: 'p' })));
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
  });

  it('a tap shows the full text, a second tap or a tap elsewhere hides it', async () => {
    const text = await cut();
    tap(text);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(FULL);
    tap(text);
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
    tap(text);
    await screen.findByRole('tooltip');
    fireEvent.pointerDown(document.body, { pointerType: 'touch' });
    fireEvent.click(document.body);
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });

  it('a tap still reaches the row it stands in', async () => {
    const onRow = vi.fn();
    const text = await cut(
      <div onClick={(e) => onRow(e.defaultPrevented)}>
        <ClampedText text={FULL} lines={1} />
      </div>,
    );
    tap(text);
    expect(onRow).toHaveBeenCalledTimes(1);
  });

  it('inside a button or a link the tap stays theirs', async () => {
    const text = await cut(
      <button type="button">
        <ClampedText text={FULL} lines={1} />
      </button>,
    );
    tap(text);
    await act(async () => {});
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('a mouse click shows nothing by itself', async () => {
    const text = await cut();
    fireEvent.pointerDown(text, { pointerType: 'mouse' });
    fireEvent.click(text);
    await act(async () => {});
    expect(screen.queryByRole('tooltip')).toBeNull();
  });
});
