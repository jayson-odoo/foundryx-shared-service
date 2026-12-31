import type { paths } from './schema.js';

const API_PREFIX = '/api/v1/omnichannel';

type Stripped<P> = P extends `${typeof API_PREFIX}${infer R}` ? R : never;

/** A public route as the host sees it, e.g. `/workflows/{workflow_id}`. */
export type PublicRoute = Stripped<keyof paths>;

export type HeadersFactory = () => HeadersInit | Promise<HeadersInit>;

export interface TransportOptions {
  /** Where the host forwards the public routes, e.g. `/api/shared`. */
  basePath: string;
  /** Extra headers per call (a host session header, never the workspace key). */
  headers?: HeadersInit | HeadersFactory;
  fetch?: typeof fetch;
}

export interface RequestOptions {
  query?: Record<string, string | number | boolean | undefined>;
  body?: unknown;
  /** Cancels the call. */
  signal?: AbortSignal;
}

export class SharedServiceError extends Error {
  constructor(
    readonly status: number,
    readonly body: unknown,
  ) {
    super(`shared service answered ${status}`);
    this.name = 'SharedServiceError';
  }
}

export interface Transport {
  request<T>(method: string, route: string, options?: RequestOptions): Promise<T>;
}

export function createTransport(options: TransportOptions): Transport {
  const base = options.basePath.replace(/\/+$/, '');
  return {
    async request<T>(method: string, route: string, req: RequestOptions = {}): Promise<T> {
      const query = new URLSearchParams();
      for (const [key, value] of Object.entries(req.query ?? {})) {
        if (value !== undefined) query.set(key, String(value));
      }
      const qs = query.toString();
      const url = `${base}${route}${qs ? `?${qs}` : ''}`;
      const extra =
        typeof options.headers === 'function' ? await options.headers() : options.headers;
      const headers = new Headers(extra);
      // A form (a file upload) goes as it is: fetch sets its own content type.
      const form = typeof FormData !== 'undefined' && req.body instanceof FormData;
      if (req.body !== undefined && !form) headers.set('Content-Type', 'application/json');
      const res = await (options.fetch ?? fetch)(url, {
        method,
        headers,
        body:
          req.body === undefined
            ? undefined
            : form
              ? (req.body as FormData)
              : JSON.stringify(req.body),
        ...(req.signal ? { signal: req.signal } : {}),
      });
      const text = await res.text();
      let parsed: unknown = text || undefined;
      try {
        if (text) parsed = JSON.parse(text);
      } catch {
        // A plain-text 500 or a proxy's HTML 502 keeps its raw text as body.
        if (res.ok) throw new SharedServiceError(res.status, text);
      }
      if (!res.ok) throw new SharedServiceError(res.status, parsed);
      return parsed as T;
    },
  };
}
