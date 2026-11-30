import { beforeEach, describe, expect, it, vi } from 'vitest';
import { partnerKeysService } from './partner-keys-service';

const apiFetch = vi.fn();
vi.mock('@/lib/api-client', () => ({
  apiFetch: (...a: unknown[]) => apiFetch(...a),
}));

beforeEach(() => {
  vi.clearAllMocks();
  apiFetch.mockResolvedValue({ data: [] });
});

describe('partnerKeysService uses the existing partner-key routes', () => {
  it('lists', async () => {
    await expect(partnerKeysService.list()).resolves.toEqual([]);
    expect(apiFetch).toHaveBeenCalledWith('/omnichannel/partner-keys');
  });

  it('mints', async () => {
    const input = {
      name: 'Server',
      clientAppId: 'app-1',
      allowedReturnOrigins: ['https://a.com'],
    };
    await partnerKeysService.mint(input);
    expect(apiFetch).toHaveBeenCalledWith('/omnichannel/partner-keys', {
      method: 'POST',
      body: JSON.stringify(input),
    });
  });

  it('replaces the allowed return origins', async () => {
    await partnerKeysService.setReturnOrigins('pk-1', ['https://a.com']);
    expect(apiFetch).toHaveBeenCalledWith('/omnichannel/partner-keys/pk-1', {
      method: 'PATCH',
      body: JSON.stringify({ allowedReturnOrigins: ['https://a.com'] }),
    });
  });

  it('revokes', async () => {
    await partnerKeysService.revoke('pk-1');
    expect(apiFetch).toHaveBeenCalledWith(
      '/omnichannel/partner-keys/pk-1/revoke',
      { method: 'POST' },
    );
  });
});
