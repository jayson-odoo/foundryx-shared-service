import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AuthBrandPanel } from './auth-brand-panel';

/**
 * #517: the default logo and illustration pointed at files under
 * `/media/foundryx/` that are not in the repository.
 */
describe('AuthBrandPanel - no tenant branding', () => {
  it('asks for no file under /media/foundryx/ and renders no <img>', () => {
    const { container } = render(<AuthBrandPanel />);
    expect(container.innerHTML).not.toContain('/media/foundryx/');
    expect(container.querySelector('img')).toBeNull();
  });

  it('shows the Foundryx text wordmark in the panel foreground colour', () => {
    render(<AuthBrandPanel />);
    const mark = screen.getByRole('img', { name: 'Foundryx' });
    // The wordmark's own colour is `text-primary`: invisible on `bg-primary`.
    expect(mark).toHaveClass('text-primary-foreground');
    expect(mark).not.toHaveClass('text-primary');
  });
});

describe('AuthBrandPanel - branded tenants (regression)', () => {
  it('shows the tenant name and never the Foundryx wordmark without a logo', () => {
    const { container } = render(
      <AuthBrandPanel
        logoSrc={null}
        brandName="Acme Co"
        illustrationSrc={null}
      />,
    );
    expect(screen.getByText('Acme Co')).toBeInTheDocument();
    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });

  it('shows the tenant logo and illustration as given', () => {
    const { container } = render(
      <AuthBrandPanel
        logoSrc="/branding/acme-logo.png"
        brandName="Acme Co"
        illustrationSrc="/branding/acme-art.svg"
      />,
    );
    const sources = Array.from(container.querySelectorAll('img'), (img) =>
      img.getAttribute('src'),
    );
    expect(sources).toEqual([
      '/branding/acme-logo.png',
      '/branding/acme-art.svg',
    ]);
    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
  });
});
