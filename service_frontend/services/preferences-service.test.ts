import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '@/lib/api-client';
import { embedAuthStore } from '@/lib/embed-auth-store';
import { preferencesService } from './preferences-service';

vi.mock('@/lib/api-client', () => ({ apiFetch: vi.fn(async () => ({ order: ['name'], widths: {}, hidden: [] })) }));

describe('saved list settings', () => {
  beforeEach(() => vi.mocked(apiFetch).mockClear());
  afterEach(() => embedAuthStore.clear());

  it('an embedded page never asks for them: its guest has none, and each ask was refused (F74)', async () => {
    embedAuthStore.set({ accessToken: 'zzt', workspaceId: '', agentId: '' });
    expect(await preferencesService.get('feedback:fx')).toBeNull();
    await preferencesService.save('feedback:fx', { order: [], widths: {}, hidden: [] });
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it('a signed-in person still gets and saves theirs', async () => {
    expect((await preferencesService.get('users'))?.order).toEqual(['name']);
    await preferencesService.save('users', { order: [], widths: {}, hidden: [] });
    expect(apiFetch).toHaveBeenCalledTimes(2);
  });
});
