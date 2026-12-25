import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { ApiError } from '@/lib/api-client';
import { DownloadsProvider, useDownloads } from './downloads-manager';

const toastError = vi.fn();
vi.mock('@/lib/toast', () => ({ toast: { error: (...a: unknown[]) => toastError(...a) } }));
vi.mock('@/services/document-service', () => ({
  documentService: {
    listDownloadJobs: vi.fn(async () => []),
    requestZip: vi.fn(),
    downloadJobUrl: vi.fn(),
  },
}));

type Ctx = ReturnType<typeof useDownloads>;
let ctx: Ctx;
function Probe() {
  ctx = useDownloads();
  return null;
}

let clicks: { href: string; download: string }[];
beforeEach(() => {
  clicks = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    clicks.push({ href: this.href, download: this.download });
  });
  URL.revokeObjectURL = vi.fn();
  render(
    <DownloadsProvider>
      <Probe />
    </DownloadsProvider>,
  );
});
afterEach(() => vi.restoreAllMocks());

describe('My downloads: a single ready file from another module (owner rule 2 Dec)', () => {
  it('adds the file as a ready entry and opens My downloads, without downloading yet', () => {
    const resolve = vi.fn(async () => 'https://api.test/f?sig=1');
    act(() => ctx.requestFile({ key: 'p3:j1:out:candidate-2.glb', filename: 'candidate-2.glb', resolve }));
    expect(ctx.open).toBe(true);
    expect(ctx.jobs).toHaveLength(1);
    expect(ctx.jobs[0]).toMatchObject({ filename: 'candidate-2.glb', status: 'ready', fileCount: 1 });
    expect(resolve).not.toHaveBeenCalled();
    expect(clicks).toHaveLength(0);
  });

  it('a second request for the same file moves it to the top, no duplicate', () => {
    const resolve = async () => 'u';
    act(() => ctx.requestFile({ key: 'a', filename: 'a.glb', resolve }));
    act(() => ctx.requestFile({ key: 'b', filename: 'b.glb', resolve }));
    act(() => ctx.requestFile({ key: 'a', filename: 'a.glb', resolve }));
    expect(ctx.jobs.map((j) => j.filename)).toEqual(['a.glb', 'b.glb']);
  });

  it('Download in My downloads fetches a fresh link at click time and saves under the file name', async () => {
    const resolve = vi.fn(async () => 'https://api.test/f?sig=fresh');
    act(() => ctx.requestFile({ key: 'k', filename: 'candidate-2.glb', resolve }));
    await act(() => ctx.download(ctx.jobs[0].id));
    expect(resolve).toHaveBeenCalledTimes(1);
    expect(clicks).toEqual([{ href: 'https://api.test/f?sig=fresh', download: 'candidate-2.glb' }]);
  });

  it('a blob URL is freed after the save starts', async () => {
    vi.useFakeTimers();
    act(() => ctx.requestFile({ key: 'p', filename: 'photo-1.png', resolve: async () => 'blob:x' }));
    await act(() => ctx.download(ctx.jobs[0].id));
    vi.advanceTimersByTime(30_000);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:x');
    vi.useRealTimers();
  });

  it('a file the server refuses to make says why (a retry cannot help)', async () => {
    const refusal = new ApiError('One file holds 10,000 rows. Filter the list first.', 422);
    act(() => ctx.requestFile({ key: 'h', filename: 'h.xlsx', resolve: async () => Promise.reject(refusal) }));
    await act(() => ctx.download(ctx.jobs[0].id));
    expect(toastError).toHaveBeenCalledWith('One file holds 10,000 rows. Filter the list first.');
  });

  it('a failed link shows an error and keeps the entry for a retry', async () => {
    act(() =>
      ctx.requestFile({ key: 'k', filename: 'c.glb', resolve: async () => Promise.reject(new Error('expired')) }),
    );
    await act(() => ctx.download(ctx.jobs[0].id));
    expect(toastError).toHaveBeenCalledWith('The file could not be downloaded. Please try again.');
    expect(clicks).toHaveLength(0);
    expect(ctx.jobs[0].status).toBe('ready');
  });
});
