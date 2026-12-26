import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import type { StaffLeadDetail } from '@foundryx/lead-capture/types/lead-capture-sources';
import LeadDetailPage from './page';

/** SHARED-SERVICE-2 guard (F484): the phone fix leaves the four cards, what they say and the two columns as they were. */
const { redeliver } = vi.hoisted(() => ({ redeliver: vi.fn() }));
vi.mock('next/navigation', () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock('@/components/common/require-permission', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/components/platform/page-header', () => ({ PageHeader: () => null }));
vi.mock('../components/use-leads-list-config', () => ({ leadHref: String }));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can: () => true }) }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDmyDateTime: () => '05/11/2026, 3:04 pm' }) }));
vi.mock('@/hooks/use-lead-capture-sources', () => ({
  useLeadRecordNav: () => ({ fetchAt: vi.fn(), buildHref: vi.fn() }),
  useLeadDetail: () => ({ detail: DETAIL, error: null, loading: false, redeliver, redelivering: null, reload: vi.fn() }),
}));

const DETAIL = {
  lead: {
    id: 'l1', sourceId: 's1', sourceName: 'Example page', platform: 'facebook', formName: 'Quote form',
    receivedAt: '2026-11-05T07:04:00Z', isTest: false,
    fields: { email: 'a@example.com' },
    answers: [{ key: 'budget_range', values: ['Low', 'High'] }],
    attribution: { campaignName: 'Spring' },
  },
  fieldLabels: { email: 'Email address' },
  deliveries: [{
    id: 'd1', status: 'failed', event: 'lead.created', attempt: 3, endpointUrl: 'https://crm.example.com/leads',
    lastStatusCode: 500, lastError: 'No answer', lastAttemptAt: '2026-11-05T07:04:00Z', nextAttemptAt: null,
  }],
} as unknown as StaffLeadDetail;

it('shows the four cards with their values, side by side on a wide screen, and sends again', async () => {
  await act(async () => void render(<LeadDetailPage params={Promise.resolve({ id: 'l1' })} />));
  for (const text of [
    'Lead', 'Form answers', 'Attribution', 'Deliveries', 'Example page', 'Quote form', 'Email address', 'a@example.com',
    'Budget range', 'Low, High', 'Campaign name', 'Spring', 'https://crm.example.com/leads', '500', 'No answer',
  ]) {
    expect(screen.getByText(text)).toBeInTheDocument();
  }
  expect(screen.getByText('Form answers').closest('.grid')).toHaveClass('gap-4', 'lg:grid-cols-2');
  await userEvent.click(screen.getByRole('button', { name: 'Redeliver' }));
  expect(redeliver).toHaveBeenCalledWith('d1');
});
