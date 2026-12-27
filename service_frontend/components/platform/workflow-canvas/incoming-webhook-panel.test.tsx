import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { WorkflowNodeConfig } from '@/types/workflows';
import { renderWithAdapter } from './test-adapter';
import { exampleRequest, IncomingWebhookPanel } from './incoming-webhook-panel';

const config: WorkflowNodeConfig = {
  contactBy: 'phone',
  contactPath: 'customer.phone',
  inputs: [{ key: 'field1', label: 'Product', type: 'text', path: 'items.0.name' }],
};

describe('IncomingWebhookPanel', () => {
  it('builds an example from the trigger settings and signs it', () => {
    const text = exampleRequest('https://ss.example/hooks/abc', config);
    expect(text).toContain('{"customer":{"phone":"+60123456789"},"items":[{"name":"example"}]}');
    expect(text).toContain("curl -X POST 'https://ss.example/hooks/abc'");
    expect(text).toContain('openssl dgst -sha256 -hmac "$SECRET"');
  });

  it('asks for a save before there is an address', () => {
    const host = { get: vi.fn(), newSecret: vi.fn() };
    renderWithAdapter(<IncomingWebhookPanel config={config} editing />, { incomingWebhook: host });
    expect(screen.getByText('Save the automation to get its address.')).toBeTruthy();
    expect(host.get).not.toHaveBeenCalled();
  });

  it('shows the secret once, after it is made', async () => {
    let made = false;
    const host = {
      get: vi.fn(async () => ({
        url: made ? 'https://ss.example/hooks/abc' : null,
        secretSet: made,
        lastRequest: null,
      })),
      newSecret: vi.fn(async () => {
        made = true;
        return { url: 'https://ss.example/hooks/abc', secret: 'whsec_once' };
      }),
    };
    renderWithAdapter(<IncomingWebhookPanel workflowId="wf1" config={config} editing />, {
      incomingWebhook: host,
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Create address' }));
    await waitFor(() => expect(screen.getByDisplayValue('whsec_once')).toBeTruthy());
    expect(screen.getByDisplayValue('https://ss.example/hooks/abc')).toBeTruthy();
    expect(screen.getByText('No requests yet.')).toBeTruthy();
  });
});
