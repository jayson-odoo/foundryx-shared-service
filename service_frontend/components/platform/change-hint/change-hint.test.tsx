import { beforeEach, describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { ChangeHint } from './change-hint';

beforeEach(() => window.localStorage.clear());

describe('ChangeHint', () => {
  it('shows one line until it is closed, then never again in this browser', async () => {
    const first = render(<ChangeHint id="a" text="New: something changed." />);
    expect(await screen.findByText('New: something changed.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.queryByText('New: something changed.')).not.toBeInTheDocument();
    first.unmount();
    render(<ChangeHint id="a" text="New: something changed." />);
    expect(screen.queryByText('New: something changed.')).not.toBeInTheDocument();
  });

  it('closes each hint on its own', async () => {
    const first = render(<ChangeHint id="a" text="First." />);
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }));
    first.unmount();
    render(<ChangeHint id="b" text="Second." />);
    expect(await screen.findByText('Second.')).toBeInTheDocument();
  });

  it('still closes when the browser keeps nothing', async () => {
    window.localStorage.setItem('change_hints_closed', 'not json');
    render(<ChangeHint id="a" text="First." />);
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }));
    expect(screen.queryByText('First.')).not.toBeInTheDocument();
  });

  it('has a touch area of 44 px', async () => {
    render(<ChangeHint id="a" text="First." />);
    expect(await screen.findByRole('button', { name: 'Close' })).toHaveClass('pointer-coarse:after:min-h-11');
  });
});
