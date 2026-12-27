import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { BrandingPreview, type BrandingPreviewProps } from './branding-preview';

const UNBRANDED: BrandingPreviewProps = {
  slogan: null,
  appName: null,
  logoUrl: null,
  illustrationUrl: null,
  tokens: null,
};

/** #517: the sign-in mock pointed at a logo file that is not in the repository. */
describe('BrandingPreview - no tenant branding', () => {
  it('asks for no file under /media/foundryx/ and renders no <img>', () => {
    const { container } = render(<BrandingPreview {...UNBRANDED} />);
    expect(container.innerHTML).not.toContain('/media/foundryx/');
    expect(container.querySelector('img')).toBeNull();
  });

  it('shows the Foundryx text wordmark, readable on the primary panel', () => {
    render(<BrandingPreview {...UNBRANDED} />);
    const mark = screen.getByRole('img', { name: 'Foundryx' });
    expect(mark).toHaveClass('text-white');
    expect(mark).not.toHaveClass('text-primary');
  });
});

describe('BrandingPreview - branded tenants', () => {
  it('never shows the Foundryx wordmark to a branded tenant without a logo', () => {
    const { container } = render(
      <BrandingPreview {...UNBRANDED} slogan="Events that scale." />,
    );
    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });

  it('counts a tenant with only a browser-tab icon as branded', () => {
    render(<BrandingPreview {...UNBRANDED} faviconUrl="/branding/acme.ico" />);
    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
  });

  it('shows the tenant logo and illustration as given', () => {
    const { container } = render(
      <BrandingPreview
        {...UNBRANDED}
        logoUrl="/branding/acme-logo.png"
        illustrationUrl="/branding/acme-art.svg"
      />,
    );
    const sources = Array.from(container.querySelectorAll('img'), (img) =>
      img.getAttribute('src'),
    );
    // Sign-in mock logo + illustration, then the app-header logo.
    expect(sources).toEqual([
      '/branding/acme-logo.png',
      '/branding/acme-art.svg',
      '/branding/acme-logo.png',
    ]);
    expect(
      screen.queryByRole('img', { name: 'Foundryx' }),
    ).not.toBeInTheDocument();
  });
});
