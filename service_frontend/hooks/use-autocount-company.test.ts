import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getCompany = vi.fn();
vi.mock('@/services/autocount-service', () => ({
  autocountService: { getCompany: (...a: unknown[]) => getCompany(...a) },
}));

const { useAutocountCompany } = await import('./use-autocount-company');

describe('useAutocountCompany', () => {
  beforeEach(() => {
    getCompany.mockReset();
    getCompany.mockResolvedValue({ id: 'c1', name: 'Acme', entities: [] });
  });

  it('asks for nothing until a company is picked (a blank id would hit the company list)', async () => {
    const { result } = renderHook(() => useAutocountCompany(''));
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(getCompany).not.toHaveBeenCalled();
    expect(result.current.detail).toBeNull();
    expect(result.current.notFound).toBe(false);
  });

  it('loads the company once one is picked', async () => {
    const { result, rerender } = renderHook(({ id }) => useAutocountCompany(id), { initialProps: { id: '' } });
    rerender({ id: 'c1' });
    await waitFor(() => expect(result.current.detail).toEqual({ id: 'c1', name: 'Acme', entities: [] }));
    expect(getCompany).toHaveBeenCalledTimes(1);
    expect(getCompany).toHaveBeenCalledWith('c1');
  });
});
