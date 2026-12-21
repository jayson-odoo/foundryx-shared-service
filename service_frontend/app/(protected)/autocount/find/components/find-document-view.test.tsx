import { render as rtlRender, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsProvider } from '@/providers/settings-provider';

function render(ui: React.ReactElement) {
  return rtlRender(<SettingsProvider>{ui}</SettingsProvider>);
}

const listCompanies = vi.fn();
vi.mock('@/services/autocount-service', () => ({
  autocountService: { listCompanies: (...a: unknown[]) => listCompanies(...a) },
}));

let granted = new Set<string>();
vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({
    can: (key: string) => granted.has(key),
    ready: true,
    permissions: granted,
  }),
}));

vi.mock('@/hooks/use-autocount-doc-lookup', () => ({
  useDocLookupTypes: () => ({ types: [], isLoading: false }),
  useDocLookup: () => ({
    phase: 'idle',
    stored: null,
    job: null,
    error: null,
    blockingJob: null,
    stopping: false,
    search: vi.fn(),
    stop: vi.fn(),
    stopBlocking: vi.fn(),
    reset: vi.fn(),
  }),
}));

vi.mock('@/components/platform/page-header', () => ({ PageHeader: () => null }));

vi.mock('./doc-search-form', () => ({
  DocSearchForm: () => <div data-testid="ac-find-form" />,
}));

const { FindDocumentView } = await import('./find-document-view');

describe('FindDocumentView (permission hint standard)', () => {
  beforeEach(() => {
    listCompanies.mockReset();
    listCompanies.mockResolvedValue({ data: [], total: 0, page: 0 });
  });

  it('without AutoCount Companies view, never asks for companies and shows the permission hint instead of the search', async () => {
    granted = new Set(['autocount.pull.read']);
    render(<FindDocumentView />);
    expect(
      screen.getByText(
        'Finding a document requires the AutoCount Companies: View permission.',
      ),
    ).toBeTruthy();
    expect(screen.queryByTestId('ac-find-form')).toBeNull();
    await waitFor(() => expect(listCompanies).not.toHaveBeenCalled());
  });

  it('with AutoCount Companies view, loads companies and shows the search', async () => {
    granted = new Set(['autocount.pull.read', 'autocount.companies.read']);
    render(<FindDocumentView />);
    expect(screen.getByTestId('ac-find-form')).toBeTruthy();
    await waitFor(() => expect(listCompanies).toHaveBeenCalledTimes(1));
  });
});
