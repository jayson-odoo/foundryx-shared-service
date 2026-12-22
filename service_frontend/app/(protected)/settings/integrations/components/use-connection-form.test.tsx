import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Form } from '@/components/ui/form';
import type { Connection, IntegrationProvider } from '@/types/integration';

const service = vi.hoisted(() => ({ providers: vi.fn(), get: vi.fn(), update: vi.fn() }));
vi.mock('@/services/integration-service', () => ({ integrationService: service }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('./use-connection-actions', () => ({ useConnectionActions: () => [] }));
vi.mock('@/components/fx/pages/w4-templates/use-fx-actor', () => ({ useFxActor: () => undefined }));

import { ConfigurationTab } from './connection-form-fields';
import { useConnectionForm } from './use-connection-form';

const PROVIDER: IntegrationProvider = {
  provider: 'example',
  type: 'email',
  title: 'Example',
  description: '',
  icon: null,
  testLabel: 'Test',
  testTarget: null,
  fields: [
    { key: 'first', label: 'First key', type: 'password', required: true, secret: true },
    { key: 'second', label: 'Second key', type: 'password', required: true, secret: true },
  ],
};
const CONNECTION: Connection = {
  id: 'c1',
  tenantId: 't1',
  provider: 'example',
  type: 'email',
  name: 'Example',
  config: {},
  status: 'UNVERIFIED',
  isActive: true,
  lastTestedAt: null,
  lastError: null,
  rateLimitPerMinute: 30,
  savedSecrets: [],
  createdAt: '2026-12-22T00:00:00Z',
  updatedAt: '2026-12-22T00:00:00Z',
};

let save: () => Promise<boolean | void> | boolean | void;

function Page() {
  const { config, form } = useConnectionForm('c1', true);
  if (!config) return null;
  save = config.onSave!;
  return (
    <Form {...form}>
      <ConfigurationTab
        form={form}
        editing
        creating={false}
        providers={[PROVIDER]}
        provider={PROVIDER}
        onProviderChange={vi.fn()}
        connection={CONNECTION}
      />
    </Form>
  );
}

describe('useConnectionForm', () => {
  it('a refused save puts the cursor in the first missing field', async () => {
    service.providers.mockResolvedValue([PROVIDER]);
    service.get.mockResolvedValue(CONNECTION);
    render(<Page />);
    await waitFor(() => expect(screen.getByDisplayValue('Example')).toBeInTheDocument());
    await act(async () => {
      expect(await save()).toBe(false);
    });
    expect(screen.getByText('First key is required.')).toBeInTheDocument();
    expect(screen.getByText('Second key is required.')).toBeInTheDocument();
    expect(document.activeElement).toHaveAttribute('name', 'credentials.first');
    expect(service.update).not.toHaveBeenCalled();
  });
});
