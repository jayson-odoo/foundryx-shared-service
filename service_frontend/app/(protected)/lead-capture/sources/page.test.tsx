import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import LeadCaptureSourcesPage from './page';

/** The one-time line about Google Forms: only once it can be chosen, only for who may connect a source. */
const { channels, rights } = vi.hoisted(() => ({ channels: vi.fn(), rights: { manage: true } }));
vi.mock('@/components/common/require-permission', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/platform/page-header', () => ({ PageHeader: () => null }));
vi.mock('@/components/platform/change-hint', () => ({
  ChangeHint: ({ children }: { children: React.ReactNode }) => <p>{children}</p>,
}));
vi.mock('@foundryx/lead-capture/sources/lead-sources', () => ({ LeadSources: () => <p>The list</p> }));
vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({ can: (key: string) => key !== 'lead_capture.manage' || rights.manage }),
}));
vi.mock('@/services/lead-capture-sources-service', () => ({ leadCaptureSourcesService: { channels } }));

const HINT = 'New: a Google Form can send its answers here as leads.';

beforeEach(() => {
  rights.manage = true;
  channels.mockReset();
});

it('says that Google Forms is new once it can be chosen', async () => {
  channels.mockResolvedValue(['facebook', 'google', 'google_forms']);
  render(<LeadCaptureSourcesPage />);
  expect(await screen.findByText(HINT)).toBeInTheDocument();
});

it.each([
  ['it is off', () => channels.mockResolvedValue(['facebook', 'google'])],
  ['the channels cannot be read', () => channels.mockRejectedValue(new Error('down'))],
])('says nothing while %s', async (_name, given) => {
  given();
  render(<LeadCaptureSourcesPage />);
  await waitFor(() => expect(channels).toHaveBeenCalled());
  expect(screen.getByText('The list')).toBeInTheDocument();
  expect(screen.queryByText(HINT)).toBeNull();
});

it('says nothing to someone who may only look', () => {
  rights.manage = false;
  render(<LeadCaptureSourcesPage />);
  expect(channels).not.toHaveBeenCalled();
  expect(screen.queryByText(HINT)).toBeNull();
});
