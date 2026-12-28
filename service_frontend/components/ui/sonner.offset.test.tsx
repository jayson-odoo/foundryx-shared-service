import { act, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { toast } from '@/lib/toast';
import { Toaster } from './sonner';

/** SHARED-SERVICE-2 guard (F666): only the phone position moved. */
it('a message keeps its place on a wide screen, stays and can be closed', async () => {
  render(<Toaster />);
  act(() => void toast.error('Not saved.'));
  expect(await screen.findByText('Not saved.')).toBeInTheDocument();
  const toaster = document.querySelector<HTMLElement>('[data-sonner-toaster]')!;
  expect(toaster.style.getPropertyValue('--offset-top')).toBe('24px');
  expect(toaster.style.getPropertyValue('--mobile-offset-left')).toBe('16px');
  expect(toaster.dataset).toMatchObject({ yPosition: 'top', xPosition: 'center' });
  expect(screen.getByRole('button', { name: 'Close toast' })).toBeInTheDocument();
});
