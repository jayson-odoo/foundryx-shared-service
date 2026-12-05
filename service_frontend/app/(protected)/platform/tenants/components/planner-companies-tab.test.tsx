import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PlannerCompaniesTab } from './planner-companies-tab';

vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ push: vi.fn(), prefetch: vi.fn() })),
  useSearchParams: vi.fn(() => new URLSearchParams()),
  usePathname: vi.fn(() => '/platform/tenants/t1'),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { permissions: ['tenants.manage_modules', 'tenants.read'] } },
    status: 'authenticated',
  }),
}));
vi.mock('@/lib/impersonation-store', () => ({ useImpersonationSession: () => null }));
vi.mock('@/services/preferences-service', () => ({
  preferencesService: { get: vi.fn().mockResolvedValue(null), save: vi.fn().mockResolvedValue(undefined) },
}));
vi.mock('@/services/terminology-service', () => ({
  terminologyService: { getTerminology: vi.fn().mockResolvedValue({}) },
}));
vi.mock('@/providers/import-activity-provider', () => ({
  useImportActivity: () => ({ openImport: vi.fn() }),
}));

const list = vi.fn();
const create = vi.fn();
const update = vi.fn();
vi.mock('@/services/planner3d-companies-service', () => ({
  planner3dCompaniesService: {
    list: (...a: unknown[]) => list(...a),
    create: (...a: unknown[]) => create(...a),
    update: (...a: unknown[]) => update(...a),
  },
}));

const acme = { id: 'c1', tenantId: 't1', code: 'acme', displayName: 'Acme Showroom', active: true };
const beta = { id: 'c2', tenantId: 't1', code: 'beta', displayName: null, active: false };

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue([acme, beta]);
});

describe('PlannerCompaniesTab', () => {
  it('lists the tenant codes with display name and active state', async () => {
    render(<PlannerCompaniesTab tenantId="t1" />);
    expect(await screen.findByText('acme')).toBeInTheDocument();
    expect(screen.getByText('beta')).toBeInTheDocument();
    expect(screen.getByText('Acme Showroom')).toBeInTheDocument();
    expect(screen.getAllByText('Active').length).toBeGreaterThanOrEqual(2); // header + badge
    expect(screen.getByText('Off')).toBeInTheDocument();
    expect(list).toHaveBeenCalledWith('t1');
  });

  it('a row click opens the Edit dialog for that code (no Open/View column)', async () => {
    render(<PlannerCompaniesTab tenantId="t1" />);
    const cell = await screen.findByText('beta');
    fireEvent.click(cell.closest('tr') as HTMLElement);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Company beta')).toBeInTheDocument();
    expect(within(dialog).getByLabelText(/Code/)).toHaveValue('beta');
  });

  it('creates a code and refreshes the list', async () => {
    const gamma = { id: 'c3', tenantId: 't1', code: 'gamma', displayName: 'Gamma', active: true };
    create.mockResolvedValue(gamma);
    render(<PlannerCompaniesTab tenantId="t1" />);
    await screen.findByText('acme');
    list.mockResolvedValue([acme, beta, gamma]);

    fireEvent.click(screen.getByRole('button', { name: /Create/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(screen.getByLabelText(/Code/), { target: { value: ' gamma ' } });
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Gamma' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(create).toHaveBeenCalledWith('t1', { code: 'gamma', displayName: 'Gamma' }));
    expect(await screen.findByText('gamma')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('shows the backend refusal next to the code and keeps the dialog open', async () => {
    create.mockRejectedValue(new Error('This code is already registered.'));
    render(<PlannerCompaniesTab tenantId="t1" />);
    await screen.findByText('acme');

    fireEvent.click(screen.getByRole('button', { name: /Create/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(screen.getByLabelText(/Code/), { target: { value: 'taken' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('This code is already registered.');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });
});

