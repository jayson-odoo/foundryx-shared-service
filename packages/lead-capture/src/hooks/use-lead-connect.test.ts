import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fakeAdapter } from '../testing';
import { useLeadConnect } from './use-lead-connect';

const popup = { location: { href: '' }, close: vi.fn() };

function post(data: unknown, origin: string, source: unknown = popup) {
  const event = new MessageEvent('message', { data, origin });
  Object.defineProperty(event, 'source', { value: source });
  act(() => {
    window.dispatchEvent(event);
  });
}

describe('useLeadConnect', () => {
  beforeEach(() => {
    popup.location.href = '';
    popup.close.mockReset();
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window);
  });
  afterEach(() => vi.restoreAllMocks());

  it('points the popup at the address and hears only that popup from that address', async () => {
    const createConnectSession = vi.fn().mockResolvedValue({ url: 'https://setup.example.com/connect#s=one' });
    const finished = vi.fn();
    const { result } = renderHook(() => useLeadConnect(fakeAdapter({ createConnectSession }), finished));
    await act(() => result.current.open({ sourceId: 'src-1' }));
    expect(createConnectSession).toHaveBeenCalledWith({ sourceId: 'src-1', returnOrigin: window.location.origin });
    expect(popup.location.href).toBe('https://setup.example.com/connect#s=one');

    const done = { type: 'lead-capture:done', sourceId: 'src-1' };
    post(done, 'https://other.example.com');
    post(done, 'https://setup.example.com', {});
    post({ type: 'something-else' }, 'https://setup.example.com');
    expect(finished).not.toHaveBeenCalled();

    post(done, 'https://setup.example.com');
    post({ type: 'lead-capture:closed' }, 'https://setup.example.com');
    expect(finished.mock.calls).toEqual([
      [{ sourceId: 'src-1', finished: true }],
      [{ sourceId: null, finished: false }],
    ]);
  });

  it('never opens an address that is not a web address', async () => {
    const adapter = fakeAdapter({ createConnectSession: async () => ({ url: 'javascript:alert(1)' }) });
    const { result } = renderHook(() => useLeadConnect(adapter, vi.fn()));
    await act(() => result.current.open());
    expect(popup.location.href).toBe('');
    expect(popup.close).toHaveBeenCalled();
    expect(result.current.error).toBe('Could not open the setup. Try again.');
  });
});
