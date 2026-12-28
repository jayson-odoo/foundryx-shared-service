import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ResourceFormConfig } from '@/components/platform/resource-form';
import type { AutocountCompany, AutocountCompanyDetail } from '@/types/autocount';
import { AutocountCompanyDetailView } from './company-detail-view';

/** SHARED-SERVICE-2 guard (F878): the page still says how a Sync now ended, as it did before it followed the run. */
const { push, error, service, entities } = vi.hoisted(() => ({
  push: vi.fn(),
  error: vi.fn(),
  service: { syncNow: vi.fn(), listRuns: vi.fn(), listEtlRuns: vi.fn() },
  entities: { onSync: null as null | ((entityType: string) => Promise<void>) },
}));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push }) }));
vi.mock('@/lib/toast', () => ({ toast: { success: vi.fn(), error, fxDone: vi.fn() } }));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can: () => true, ready: true }) }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDateTime: String }) }));
vi.mock('@/services/autocount-service', () => ({ autocountService: service }));
vi.mock('@/components/common/container', () => ({
  Container: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock('@/components/platform/resource-list', () => ({ ResourceList: () => null }));
vi.mock('@/components/platform/resource-form', () => ({
  ResourceForm: ({ config }: { config: ResourceFormConfig<AutocountCompany> }) => (
    <>{config.tabs.map((tab) => <section key={tab.id}>{tab.render({ editing: false })}</section>)}</>
  ),
}));
vi.mock('./use-runs-list-config', () => ({ useAutocountRunsListConfig: () => ({}) }));
vi.mock('./use-entities-list-config', () => ({
  useAutocountEntitiesListConfig: (options: { onSync: (entityType: string) => Promise<void> }) => {
    entities.onSync = options.onSync;
    return {};
  },
}));
vi.mock('./sink-target-section', () => ({ SinkTargetSection: () => null }));
vi.mock('@/hooks/use-terminology', () => ({
  useTerminology: () => ({ ready: true, label: () => 'Customer', labelPlural: () => 'Customers', t: String }),
}));
vi.mock('@/hooks/use-autocount-company', () => ({
  useAutocountCompany: () => ({ detail: DETAIL, isLoading: false, notFound: false, reload: vi.fn() }),
}));

const DETAIL = {
  company: {
    id: 'c1', connectionId: 'conn-1', databaseName: 'DB', companyName: 'Example', name: 'Example', isActive: true,
    sinkImpl: 'logging', sinkConnectionId: null, sorentoCompanyCode: null, createdAt: null, sourceKind: 'api',
    documentPrerequisites: [],
  },
  entities: [],
} as unknown as AutocountCompanyDetail;

async function sync(job: object) {
  service.syncNow.mockResolvedValue({ id: 'j1', error: null, result: null, ...job });
  render(<AutocountCompanyDetailView companyId="c1" />);
  await act(async () => entities.onSync!('customer'));
}

beforeEach(() => vi.clearAllMocks());

describe('Sync now', () => {
  it.each([
    ['the records', { status: 'completed', result: { fetched: 3, failed: 0 } }, 'Customer: 3 record(s) fetched.'],
    ['no change', { status: 'completed', result: { fetched: 0, failed: 0 } }, 'Customer: no changes since last sync.'],
    ['what failed', { status: 'completed', result: { fetched: 3, failed: 2 } }, 'Customer: 2 document(s) could not be mapped.'],
    ['a failed run', { status: 'failed', error: 'No answer' }, 'Customer sync failed.'],
  ])('says %s at once when the run is over', async (_, job, title) => {
    await sync(job);
    expect(screen.getByTestId('sync-outcome')).toHaveTextContent(title);
    expect(push).not.toHaveBeenCalled();
  });

  it('says that it started when a worker has it', async () => {
    service.listRuns.mockReturnValue(new Promise(() => {}));
    service.listEtlRuns.mockReturnValue(new Promise(() => {}));
    await sync({ status: 'queued' });
    expect(screen.getByTestId('sync-outcome')).toHaveTextContent('Customer sync started.');
  });

  it('opens the batch when it waits for approval', async () => {
    await sync({ status: 'needs_review' });
    expect(push).toHaveBeenCalledTimes(1);
  });

  it('says why when it could not start', async () => {
    service.syncNow.mockRejectedValue(new Error('x'));
    render(<AutocountCompanyDetailView companyId="c1" />);
    await act(async () => entities.onSync!('customer'));
    expect(error).toHaveBeenCalledWith('That sync could not be started.');
  });
});
