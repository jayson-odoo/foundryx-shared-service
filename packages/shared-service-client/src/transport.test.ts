import { createServer, type IncomingMessage, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { SharedServiceError, createTransport } from './transport';

interface Seen {
  method?: string;
  url?: string;
  host?: string;
  contentType?: string;
  body: string;
}

let server: Server;
let origin = '';
let seen: Seen = { body: '' };

async function readBody(req: IncomingMessage): Promise<string> {
  let out = '';
  for await (const chunk of req) out += chunk;
  return out;
}

beforeAll(async () => {
  server = createServer(async (req, res) => {
    seen = {
      method: req.method,
      url: req.url,
      contentType: req.headers['content-type'],
      host: req.headers['x-host-session'] as string | undefined,
      body: await readBody(req),
    };
    if (req.url?.startsWith('/api/shared/workflows/missing')) {
      res.writeHead(404, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ detail: 'Workflow not found' }));
    } else if (req.url?.startsWith('/api/shared/workflows/broken')) {
      res.writeHead(500, { 'Content-Type': 'text/plain' });
      res.end('Internal Server Error');
    } else if (req.method === 'DELETE') {
      res.writeHead(204).end();
    } else {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ items: [] }));
    }
  });
  await new Promise<void>((ok) => server.listen(0, '127.0.0.1', ok));
  origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

afterAll(() => new Promise<void>((ok) => server.close(() => ok())));

describe('createTransport', () => {
  it('joins the base path (trailing slash trimmed), route and query, and sends headers', async () => {
    const t = createTransport({
      basePath: `${origin}/api/shared/`,
      headers: async () => ({ 'x-host-session': 'abc' }),
    });
    const out = await t.request<{ items: unknown[] }>('GET', '/workflows', {
      query: { limit: 5, cursor: undefined },
    });
    expect(out).toEqual({ items: [] });
    expect(seen.url).toBe('/api/shared/workflows?limit=5');
    expect(seen.host).toBe('abc');
  });

  it('sends a JSON body with its content type', async () => {
    const t = createTransport({ basePath: `${origin}/api/shared` });
    await t.request('POST', '/workflows', { body: { name: 'Welcome' } });
    expect(seen.method).toBe('POST');
    expect(seen.contentType).toBe('application/json');
    expect(JSON.parse(seen.body)).toEqual({ name: 'Welcome' });
  });

  it('returns undefined for a 204 answer', async () => {
    const t = createTransport({ basePath: `${origin}/api/shared` });
    await expect(t.request('DELETE', '/workflows/w1')).resolves.toBeUndefined();
  });

  it('raises a typed error carrying status and body on a 4xx answer', async () => {
    const t = createTransport({ basePath: `${origin}/api/shared` });
    const err = await t.request('GET', '/workflows/missing').catch((e: unknown) => e);
    expect(err).toBeInstanceOf(SharedServiceError);
    expect((err as SharedServiceError).status).toBe(404);
    expect((err as SharedServiceError).body).toEqual({ detail: 'Workflow not found' });
  });

  it('keeps the raw text as body when a non-2xx answer is not JSON', async () => {
    const t = createTransport({ basePath: `${origin}/api/shared` });
    const err = await t.request('GET', '/workflows/broken').catch((e: unknown) => e);
    expect(err).toBeInstanceOf(SharedServiceError);
    expect((err as SharedServiceError).status).toBe(500);
    expect((err as SharedServiceError).body).toBe('Internal Server Error');
  });
});
