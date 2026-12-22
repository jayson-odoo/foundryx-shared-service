import { describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';

vi.mock('next-themes', () => ({ useTheme: () => ({ theme: 'light' }) }));

import { Toaster } from '@/components/ui/sonner';
import { toast } from '@/lib/toast';
import { REFUSAL_TOAST, REFUSAL_TOASTER } from './planner-app';

describe('planner refusal toaster (real sonner)', () => {
  it('renders the refusal in its own bottom toaster, 72 px up, and never in the house toaster', async () => {
    render(
      <>
        <Toaster />
        <Toaster {...REFUSAL_TOASTER} />
      </>,
    );
    act(() => {
      toast.error('No room to turn here', REFUSAL_TOAST);
    });
    const lists = await vi.waitFor(() => {
      const found = Array.from(document.querySelectorAll<HTMLElement>('ol[data-sonner-toaster]'));
      if (!found.some((ol) => ol.textContent?.includes('No room to turn here'))) throw new Error('not yet');
      return found;
    });
    const holder = lists.filter((ol) => ol.textContent?.includes('No room to turn here'));
    expect(holder).toHaveLength(1);
    expect(holder[0].getAttribute('data-y-position')).toBe('bottom');
    expect(holder[0].style.getPropertyValue('--offset-bottom')).toBe('72px');
    expect(holder[0].style.getPropertyValue('--mobile-offset-bottom')).toBe('72px');
  });
});
