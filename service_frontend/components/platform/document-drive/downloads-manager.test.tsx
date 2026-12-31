import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { documentService } from '@/services/document-service';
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

vi.mock('next-auth/react', () => ({ getSession: vi.fn(async () => null), signOut: vi.fn() }));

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

describe('My downloads: a list export (standing rule L23)', () => {
  const job = { id: 'j1', filename: 'document-types.csv', status: 'pending' as const, fileCount: 1, error: null, createdAt: '2026-12-29T00:00:00Z', readyAt: null };

  it('shows the started job and opens My downloads', async () => {
    // Opening My downloads asks the server, which lists the job by then.
    vi.mocked(documentService.listDownloadJobs).mockResolvedValue([job]);
    await act(() => ctx.requestExport(async () => job));
    expect(ctx.open).toBe(true);
    expect(ctx.jobs).toEqual([job]);
    expect(ctx.activeCount).toBe(1);
  });

  it('keeps asking after one failed check, so a ready file is never shown as queued', async () => {
    vi.useFakeTimers();
    const list = vi.mocked(documentService.listDownloadJobs);
    list.mockReset();
    list.mockResolvedValueOnce([job]).mockRejectedValueOnce(new Error('503')).mockResolvedValue([{ ...job, status: 'ready' }]);
    await act(() => ctx.requestExport(async () => job));
    for (let i = 0; i < 4; i += 1) await act(() => vi.advanceTimersByTimeAsync(2_500));
    expect(ctx.jobs[0].status).toBe('ready');
    vi.useRealTimers();
  });

  it('says so when the ready file cannot be fetched', async () => {
    vi.mocked(documentService.downloadJobUrl).mockRejectedValue(new Error('404'));
    await act(() => ctx.download('j1'));
    expect(toastError).toHaveBeenCalledWith('The file could not be downloaded. Please try again.');
  });

  it.each([
    [new ApiError('Too many rows for one file.', 422), 'Too many rows for one file.'],
    [new ApiError('Internal Server Error', 500), 'The export could not start. Please try again.'],
  ])('says why an export did not start', async (error, words) => {
    const started = await act(() => ctx.requestExport(async () => Promise.reject(error)));
    expect(started).toBe(false);
    expect(toastError).toHaveBeenCalledWith(words);
    expect(ctx.open).toBe(false);
  });
});
