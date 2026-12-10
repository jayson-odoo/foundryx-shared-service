import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const listJobs = vi.fn().mockResolvedValue({ items: [], total: 0 });
vi.mock('@/services/jobs-service', () => ({ jobsService: { listJobs: (...a: unknown[]) => listJobs(...a) } }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDateTime: () => '' }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('./use-job-actions', () => ({ useJobActions: () => [] }));

import { useJobsListConfig } from './use-jobs-list-config';

describe('useJobsListConfig fetcher', () => {
  it('sends the search box text to the server with the page and segment', async () => {
    const { result } = renderHook(() => useJobsListConfig());
    const out = await result.current.fetcher({
      page: 1,
      pageSize: 25,
      search: '3D Planner',
      segment: 'done',
    } as Parameters<typeof result.current.fetcher>[0]);
    expect(listJobs).toHaveBeenCalledWith({ page: 1, pageSize: 25, status: 'done', search: '3D Planner' });
    expect(out).toEqual({ data: [], total: 0, page: 1 });
  });
});
