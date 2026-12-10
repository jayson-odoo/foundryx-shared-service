import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '@/lib/api-client';
import type { PlannerViewCapture } from '@/types/planner3d-public';

const publicFetch = vi.fn();
vi.mock('@/lib/api-client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api-client')>()),
  publicFetch: (...a: unknown[]) => publicFetch(...a),
}));

import {
  placeableCategories,
  realPlannerPublicService,
  toPlannerProduct,
  type CatalogueProductRow,
} from './planner-public-service.real';

const ROW: CatalogueProductRow = {
  code: 'WC-1',
  name: 'Wall WC',
  category_code: 'wc',
  category_name: 'Toilets',
  length_mm: 520,
  width_mm: 360,
  height_mm: 400,
  thumbnail_url: null,
  model_url: 'https://files.example.invalid/wc.glb',
  front_side: 'width',
  mounting_height_mm: 400,
  facing_deg: 90,
  list_price: '0.00',
  currency: 'MYR',
};

describe('planner catalogue mapping', () => {
  it('never offers a product without a model or a size', () => {
    expect(toPlannerProduct({ ...ROW, model_url: null })).toBeNull();
    expect(toPlannerProduct({ ...ROW, height_mm: null })).toBeNull();
    expect(toPlannerProduct(ROW)).not.toBeNull();
  });

  it('treats a 0 price as no price', () => {
    expect(toPlannerProduct(ROW)?.listPrice).toBeNull();
    expect(toPlannerProduct({ ...ROW, list_price: '120.00' })?.listPrice).toBe('120.00');
  });

  it('lists only categories that have a product', () => {
    const product = toPlannerProduct(ROW)!;
    const cats = placeableCategories(
      [
        { code: 'wc', name: 'Toilets', parent_code: null, display_order: 1 },
        { code: 'tap', name: 'Taps', parent_code: null, display_order: 2 },
      ],
      [product],
    );
    expect(cats.map((c) => c.code)).toEqual(['wc']);
  });
});

describe('planner config call', () => {
  afterEach(() => publicFetch.mockReset());

  it('maps the uniform 404 to "not available" (null), and rethrows anything else', async () => {
    publicFetch.mockRejectedValueOnce(new ApiError('This page is not available.', 404));
    await expect(realPlannerPublicService.config('acme')).resolves.toBeNull();
    publicFetch.mockRejectedValueOnce(new ApiError('Too many requests.', 429));
    await expect(realPlannerPublicService.config('acme')).rejects.toBeInstanceOf(ApiError);
  });

  it('never calls the backend for a code the backend would refuse', async () => {
    await expect(realPlannerPublicService.config('..')).resolves.toBeNull();
    await expect(realPlannerPublicService.config('a/b')).resolves.toBeNull();
    expect(publicFetch).not.toHaveBeenCalled();
    publicFetch.mockResolvedValueOnce({ displayName: 'X', logoUrl: null, primaryColor: null, rendersEnabled: false });
    await realPlannerPublicService.config('Acme-Bath');
    expect(publicFetch).toHaveBeenCalledWith('/public/planner3d/Acme-Bath/config');
  });
});

describe('planner save and share (slice 3)', () => {
  afterEach(() => publicFetch.mockReset());
  const input = {
    ref: 'K7QX2',
    person: { name: 'A', mobile: '+60120000000', email: '' },
    room: { shape: 'rectangle' as const, widthMm: 2400, lengthMm: 1800, heightMm: 2600 },
    lines: [{ lineId: 'i0', productCode: 'P1', quantity: 1, zone: null }],
    scene: {},
  };
  const saved = { designId: 'dsn_a', revision: 1, editToken: 't', shareUrl: 'https://x/p/acme/planner?design=dsn_a' };

  it('posts a new design with contact consent and no token', async () => {
    publicFetch.mockResolvedValueOnce(saved);
    const result = await realPlannerPublicService.saveDesign('acme', input, null);
    expect(result).toEqual({ ok: true, saved });
    const [path, init] = publicFetch.mock.calls[0];
    expect(path).toBe('/public/planner3d/acme/designs');
    expect(init.method).toBe('POST');
    const body = JSON.parse(init.body);
    expect(body.consent).toEqual({ contact: true, marketing: false });
    expect(body._hp_company).toBe('');
    expect(init.headers).toBeUndefined();
  });

  it('puts with the edit token when saving again', async () => {
    publicFetch.mockResolvedValueOnce({ ...saved, revision: 2 });
    await realPlannerPublicService.saveDesign('acme', input, { designId: 'dsn_a', editToken: 't' });
    const [path, init] = publicFetch.mock.calls[0];
    expect(path).toBe('/public/planner3d/acme/designs/dsn_a');
    expect(init.method).toBe('PUT');
    expect(init.headers).toEqual({ 'X-Planner3d-Edit-Token': 't' });
  });

  it('maps refusals to plain results', async () => {
    publicFetch.mockRejectedValueOnce(new ApiError('x', 422, null, undefined, 'invalid_design', { fields: ['mobile'] }));
    expect(await realPlannerPublicService.saveDesign('acme', input, null)).toEqual({ ok: false, kind: 'fields', fields: ['mobile'] });
    publicFetch.mockRejectedValueOnce(
      new ApiError('x', 422, null, undefined, 'unavailable_products', { unavailableCodes: ['P1'] }),
    );
    expect(await realPlannerPublicService.saveDesign('acme', input, null)).toEqual({ ok: false, kind: 'unavailable', codes: ['P1'] });
    publicFetch.mockRejectedValueOnce(new ApiError('x', 429, 60, undefined, 'rate_limited'));
    expect(await realPlannerPublicService.saveDesign('acme', input, null)).toEqual({ ok: false, kind: 'busy' });
    publicFetch.mockRejectedValueOnce(new ApiError('x', 404, null, undefined, 'not_found'));
    expect(await realPlannerPublicService.saveDesign('acme', input, { designId: 'dsn_a', editToken: 't' })).toEqual({
      ok: false,
      kind: 'gone',
    });
    publicFetch.mockRejectedValueOnce(new Error('network'));
    expect(await realPlannerPublicService.saveDesign('acme', input, null)).toEqual({ ok: false, kind: 'error' });
  });

  it('reads a shared design, null when not found', async () => {
    publicFetch.mockResolvedValueOnce({ designId: 'dsn_a', revision: 1, ref: null, room: {}, lines: [], scene: {}, savedAt: 'x' });
    expect((await realPlannerPublicService.design('acme', 'dsn_a'))?.designId).toBe('dsn_a');
    expect(publicFetch.mock.calls[0][0]).toBe('/public/planner3d/acme/designs/dsn_a');
    publicFetch.mockRejectedValueOnce(new ApiError('x', 404));
    expect(await realPlannerPublicService.design('acme', 'dsn_a')).toBeNull();
    expect(await realPlannerPublicService.design('acme', '../x')).toBeNull();
  });
});

describe('planner captures and renders (slice 5)', () => {
  afterEach(() => publicFetch.mockReset());
  const input = {
    ref: null,
    person: { name: 'A', mobile: '+60120000000', email: '' },
    room: { shape: 'rectangle' as const, widthMm: 2400, lengthMm: 1800, heightMm: 2600 },
    lines: [{ lineId: 'i0', productCode: 'P1', quantity: 1, zone: null }],
    scene: {},
  };
  const saved = { designId: 'dsn_a', revision: 1, editToken: 't', shareUrl: 'https://x/p/acme/planner?design=dsn_a' };
  const png = () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' });
  const views: PlannerViewCapture[] = [
    { name: 'hero' as const, maskColours: { i0: '#ff1234' }, scene: png(), depth: png(), mask: png() },
    { name: 'top' as const, maskColours: {}, scene: png(), depth: png(), mask: png() },
  ];
  const edit = { designId: 'dsn_a', editToken: 't' };
  const job = {
    jobId: 'job_1',
    status: 'queued',
    view: 'hero',
    revision: 1,
    prompt: 'warmer lighting',
    files: [],
    products: [],
    error: null,
  };

  it('sends captures as multipart: payload JSON with views, three PNG parts per view', async () => {
    publicFetch.mockResolvedValueOnce(saved);
    await realPlannerPublicService.saveDesign('acme', input, null, views);
    const [path, init] = publicFetch.mock.calls[0];
    expect(path).toBe('/public/planner3d/acme/designs');
    expect(init.body).toBeInstanceOf(FormData);
    const form = init.body as FormData;
    const payload = JSON.parse(form.get('payload') as string);
    expect(payload.views).toEqual([
      { name: 'hero', maskColours: { i0: '#ff1234' } },
      { name: 'top', maskColours: {} },
    ]);
    expect(payload.consent).toEqual({ contact: true, marketing: false });
    expect(payload.lines).toEqual(input.lines);
    const names = Array.from(form.keys()).filter((k) => k !== 'payload').sort();
    expect(names).toEqual(
      ['capture:hero:depth', 'capture:hero:mask', 'capture:hero:scene', 'capture:top:depth', 'capture:top:mask', 'capture:top:scene'],
    );
    expect(form.get('capture:hero:scene')).toBeInstanceOf(Blob);
  });

  it('saves again with captures as a multipart PUT with the token; no captures = plain JSON', async () => {
    publicFetch.mockResolvedValueOnce(saved);
    await realPlannerPublicService.saveDesign('acme', input, edit, views);
    expect(publicFetch.mock.calls[0][1].method).toBe('PUT');
    expect(publicFetch.mock.calls[0][1].headers).toEqual({ 'X-Planner3d-Edit-Token': 't' });
    expect(publicFetch.mock.calls[0][1].body).toBeInstanceOf(FormData);
    publicFetch.mockResolvedValueOnce(saved);
    await realPlannerPublicService.saveDesign('acme', input, null, []);
    expect(typeof publicFetch.mock.calls[1][1].body).toBe('string');
    expect(JSON.parse(publicFetch.mock.calls[1][1].body).views).toBeUndefined();
  });

  it('starts a render with the edit token and reads it back', async () => {
    publicFetch.mockResolvedValueOnce(job);
    expect(await realPlannerPublicService.startRender('acme', edit, { view: 'hero', prompt: 'warmer lighting' })).toEqual({
      ok: true,
      render: job,
    });
    const [path, init] = publicFetch.mock.calls[0];
    expect(path).toBe('/public/planner3d/acme/designs/dsn_a/renders');
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({ 'X-Planner3d-Edit-Token': 't' });
    expect(JSON.parse(init.body)).toEqual({ view: 'hero', prompt: 'warmer lighting' });

    publicFetch.mockResolvedValueOnce({ ...job, status: 'running' });
    const read = await realPlannerPublicService.render('acme', edit, 'job_1');
    expect(read.ok && read.render.status).toBe('running');
    expect(publicFetch.mock.calls[1][0]).toBe('/public/planner3d/acme/designs/dsn_a/renders/job_1');
    expect(publicFetch.mock.calls[1][1].headers).toEqual({ 'X-Planner3d-Edit-Token': 't' });
  });

  it('maps render refusals to plain results', async () => {
    const start = () => realPlannerPublicService.startRender('acme', edit, { view: 'hero', prompt: '' });
    publicFetch.mockRejectedValueOnce(new ApiError('x', 429, 60, undefined, 'rate_limited'));
    expect(await start()).toEqual({ ok: false, kind: 'limit' });
    publicFetch.mockRejectedValueOnce(new ApiError('x', 409, null, undefined, 'renders_unavailable'));
    expect(await start()).toEqual({ ok: false, kind: 'unavailable' });
    publicFetch.mockRejectedValueOnce(new ApiError('x', 404, null, undefined, 'not_found'));
    expect(await start()).toEqual({ ok: false, kind: 'gone' });
    publicFetch.mockRejectedValueOnce(new ApiError('x', 422, null, undefined, 'view_not_saved'));
    expect(await start()).toEqual({ ok: false, kind: 'error' });
    publicFetch.mockRejectedValueOnce(new Error('network'));
    expect(await realPlannerPublicService.render('acme', edit, 'job_1')).toEqual({ ok: false, kind: 'error' });
    // A 429 on the poll is "slow down", never the render limit.
    publicFetch.mockRejectedValueOnce(new ApiError('x', 429, 60, undefined, 'rate_limited'));
    expect(await realPlannerPublicService.render('acme', edit, 'job_1')).toEqual({ ok: false, kind: 'busy' });
  });
});
