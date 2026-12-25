import { Suspense } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { StaffLeadDetail } from '@foundryx/lead-capture/types/lead-capture-sources';
import LeadDetailPage from './page';

const leadDetail = vi.fn();
const redeliver = vi.fn();
vi.mock('@/services/lead-capture-sources-service', () => ({
  leadCaptureSourcesService: {
    leadDetail: (id: string) => leadDetail(id),
    redeliver: (id: string) => redeliver(id),
  },
}));
vi.mock('next/navigation', () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can: () => true }) }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDmyDateTime: (v: string) => v }) }));
vi.mock('@/components/common/require-permission', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/platform/page-header', () => ({ PageHeader: () => null }));

const detail = {
  lead: {
    id: 'l1', sourceName: 'Sample page', platform: 'facebook', formName: 'Sample form', fields: {}, answers: [],
    attribution: {}, isTest: false, receivedAt: '2026-09-01T00:00:00Z',
  },
  deliveries: [
    {
      id: 'd1', leadId: 'l1', event: 'lead.created', status: 'SUCCESS', attempt: 1, nextAttemptAt: null,
      lastStatusCode: 200, lastError: null, endpointUrl: 'https://consumer.example/leads', lastAttemptAt: null, createdAt: null,
    },
  ],
  personalDataDeletedAt: null,
  fieldLabels: {},
} as unknown as StaffLeadDetail;
const cleaned = { ...detail, personalDataDeletedAt: '2026-12-22T19:20:00Z' };

const open = () =>
  act(async () => {
    render(
      <Suspense>
        <LeadDetailPage params={Promise.resolve({ id: 'l1' })} />
      </Suspense>,
    );
  });

beforeEach(() => vi.clearAllMocks());

describe('Lead page', () => {
  it('offers Redeliver on a lead that still has its data', async () => {
    leadDetail.mockResolvedValue(detail);
    await open();
    expect(await screen.findByRole('button', { name: 'Redeliver' })).toBeInTheDocument();
    expect(screen.queryByText('Personal data deleted')).not.toBeInTheDocument();
  });

  it('says when the data was deleted and offers no Redeliver', async () => {
    leadDetail.mockResolvedValue(cleaned);
    await open();
    expect(await screen.findByText('Personal data deleted')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Redeliver' })).not.toBeInTheDocument();
  });

  it('drops Redeliver when the lead was cleaned while the page was open', async () => {
    leadDetail.mockResolvedValueOnce(detail).mockResolvedValue(cleaned);
    redeliver.mockRejectedValue(new Error('refused'));
    await open();
    fireEvent.click(await screen.findByRole('button', { name: 'Redeliver' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Redeliver' })).not.toBeInTheDocument());
  });
});
