'use client';

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { documentService } from '@/services/document-service';
import { ApiError } from '@/lib/api-client';
import { toast } from '@/lib/toast';
import type { DownloadJob, ZipRequest } from '@/types/documents';

/**
 * One ready file another module hands to My downloads (e.g. a 3D Planner
 * model). `key` identifies the file so a second request moves it to the top
 * instead of adding a duplicate; `resolve` returns, at click time, a fresh
 * signed link or a blob URL (signed links expire, so none is held in the list).
 */
export interface FileDownloadRequest {
  key: string;
  filename: string;
  resolve: () => Promise<string>;
}

interface DownloadsValue {
  jobs: DownloadJob[];
  activeCount: number;
  open: boolean;
  setOpen: (open: boolean) => void;
  requestZip: (req: ZipRequest) => Promise<void>;
  /** Start a list export and show its file in My downloads. */
  requestExport: (start: () => Promise<DownloadJob>) => Promise<void>;
  /** Add one ready file to My downloads and open it there. */
  requestFile: (req: FileDownloadRequest) => void;
  download: (jobId: string) => Promise<void>;
}

/** Ids of client-session file entries; never collide with server job ids. */
const FILE_PREFIX = 'file:';

function saveLink(url: string, name: string): void {
  if (typeof document === 'undefined') return;
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.rel = 'noopener';
  a.click();
}

const DownloadsContext = createContext<DownloadsValue | null>(null);

const POLL_MS = 2500;

export function DownloadsProvider({ children }: { children: ReactNode }) {
  const [serverJobs, setJobs] = useState<DownloadJob[]>([]);
  // Single ready files handed over by other modules this session (no server
  // feed, like the upload drawer); their link resolvers live beside them.
  const [fileJobs, setFileJobs] = useState<DownloadJob[]>([]);
  const resolvers = useRef(new Map<string, () => Promise<string>>());
  const [open, setOpen] = useState(false);
  const jobs = useMemo(() => [...fileJobs, ...serverJobs], [fileJobs, serverJobs]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refresh = useCallback(async () => {
    try {
      setJobs(await documentService.listDownloadJobs());
    } catch {
      /* non-critical */
    }
  }, []);

  // Poll only while something is in flight (stop when all settled).
  useEffect(() => {
    const inFlight = serverJobs.some((j) => j.status === 'pending' || j.status === 'processing');
    if (timer.current) clearTimeout(timer.current);
    if (inFlight) {
      timer.current = setTimeout(() => void refresh(), POLL_MS);
    }
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [serverJobs, refresh]);

  // Initial load when the drawer first opens.
  useEffect(() => {
    if (open) void refresh();
  }, [open, refresh]);

  const showJob = useCallback((job: DownloadJob) => {
    setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
    setOpen(true);
  }, []);

  const requestZip = useCallback(
    async (req: ZipRequest) => showJob(await documentService.requestZip(req)),
    [showJob],
  );

  const requestExport = useCallback(
    async (start: () => Promise<DownloadJob>) => {
      try {
        showJob(await start());
      } catch (e) {
        // A 422 names the reason (too many rows); anything else is a retry.
        toast.error(
          e instanceof ApiError && e.status === 422
            ? e.message
            : 'The export could not start. Please try again.',
        );
      }
    },
    [showJob],
  );

  const requestFile = useCallback((req: FileDownloadRequest) => {
    const id = `${FILE_PREFIX}${req.key}`;
    resolvers.current.set(id, req.resolve);
    const now = new Date().toISOString();
    const job: DownloadJob = {
      id,
      filename: req.filename,
      status: 'ready',
      fileCount: 1,
      error: null,
      createdAt: now,
      readyAt: now,
    };
    setFileJobs((prev) => [job, ...prev.filter((j) => j.id !== id)]);
    setOpen(true);
  }, []);

  const download = useCallback(
    async (jobId: string) => {
      const resolve = resolvers.current.get(jobId);
      if (resolve) {
        const name = jobs.find((j) => j.id === jobId)?.filename ?? 'download';
        try {
          // A signed link is served as an attachment and a blob URL carries the
          // download name: either way the browser saves the file and the page
          // stays where it is. A blob URL is freed once the save has started.
          const url = await resolve();
          saveLink(url, name);
          if (url.startsWith('blob:')) setTimeout(() => URL.revokeObjectURL(url), 30_000);
        } catch {
          toast.error('The file could not be downloaded. Please try again.');
        }
        return;
      }
      const { url, filename } = await documentService.downloadJobUrl(jobId);
      // Prefer the filename we already hold from the job list (authoritative);
      // the service's object-URL path can't always recover it from headers.
      const name = jobs.find((j) => j.id === jobId)?.filename ?? filename;
      if (typeof document !== 'undefined') {
        saveLink(url, name);
        // Free the object URL (the ZIP blob can be large) once the download has
        // started - without this every download leaks the archive for the page
        // lifetime. Delay so the browser has read the blob.
        if (url.startsWith('blob:')) setTimeout(() => URL.revokeObjectURL(url), 30_000);
      }
    },
    [jobs],
  );

  const value = useMemo<DownloadsValue>(
    () => ({
      jobs,
      activeCount: jobs.filter((j) => j.status === 'pending' || j.status === 'processing').length,
      open,
      setOpen,
      requestZip,
      requestExport,
      requestFile,
      download,
    }),
    [jobs, open, requestZip, requestExport, requestFile, download],
  );

  return <DownloadsContext.Provider value={value}>{children}</DownloadsContext.Provider>;
}

export function useDownloads(): DownloadsValue {
  const ctx = useContext(DownloadsContext);
  if (!ctx) throw new Error('useDownloads must be used within DownloadsProvider');
  return ctx;
}
