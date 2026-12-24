import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { TooltipProvider } from '@/components/ui/tooltip';
import { ClampedText } from './clamped-text';

/** SHARED-SERVICE-2 guard (F957): the tap comes on top of the mouse, it replaces nothing. */
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(387);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(255);
});
afterEach(() => vi.restoreAllMocks());

it('the mouse shows the full text of a cut name, and Escape hides it', async () => {
  render(
    <TooltipProvider delayDuration={0}>
      <ClampedText text="A very long follower name" lines={1} />
    </TooltipProvider>,
  );
  await act(async () => {});
  const user = userEvent.setup();
  await user.hover(screen.getByText('A very long follower name'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('A very long follower name');
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument());
});
