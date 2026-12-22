/**
 * Mock for the public planner (frontend-first build, PLANNER-3D-PUBLIC-S1). The
 * real service is the wired boundary; this mock backs the component tests and
 * mirrors the backend's development sample catalogue (neutral sample models).
 */
import type {
  PlannerCatalogue,
  PlannerProduct,
  PlannerPublicConfig,
  PlannerRender,
  PlannerRenderResult,
} from '@/types/planner3d-public';
import type { PlannerPublicService } from './planner-public-service';

function sample(
  code: string,
  name: string,
  categoryCode: string,
  categoryName: string,
  sizes: [number, number, number],
  file: string,
  extra: Partial<PlannerProduct> = {},
): PlannerProduct {
  return {
    code,
    name,
    categoryCode,
    categoryName,
    lengthMm: sizes[0],
    widthMm: sizes[1],
    heightMm: sizes[2],
    thumbnailUrl: null,
    modelUrl: `/planner3d-samples/${file}`,
    frontSide: null,
    mountingHeightMm: null,
    facingDeg: 0,
    listPrice: null,
    currency: null,
    ...extra,
  };
}

export const SAMPLE_PRODUCTS: PlannerProduct[] = [
  sample('SMP-WC-01', 'Sample floor toilet', 'toilets', 'Toilets', [680, 380, 780], 'sample-toilet.glb', {
    frontSide: 'width',
    listPrice: '890.00',
    currency: 'MYR',
  }),
  sample('SMP-VAN-80', 'Sample basin cabinet 800', 'basins', 'Basin cabinets', [800, 460, 850], 'sample-vanity-800.glb', {
    listPrice: '1450.00',
    currency: 'MYR',
  }),
  sample('SMP-VAN-60', 'Sample basin cabinet 600', 'basins', 'Basin cabinets', [600, 460, 850], 'sample-vanity-600.glb', {
    listPrice: '1190.00',
    currency: 'MYR',
  }),
  sample('SMP-MIR-01', 'Sample mirror cabinet', 'mirrors', 'Mirrors', [600, 140, 700], 'sample-mirror.glb', {
    mountingHeightMm: 1150,
    listPrice: '520.00',
    currency: 'MYR',
  }),
  sample('SMP-SHW-01', 'Sample shower tray', 'showers', 'Showers', [900, 900, 60], 'sample-shower-tray.glb', {
    listPrice: '640.00',
    currency: 'MYR',
  }),
  sample('SMP-BTH-01', 'Sample bathtub', 'bathtubs', 'Bathtubs', [1700, 750, 580], 'sample-bathtub.glb', {
    listPrice: '2390.00',
    currency: 'MYR',
  }),
  sample('SMP-TAL-01', 'Sample tall cabinet', 'storage', 'Storage', [400, 350, 1800], 'sample-tall-cabinet.glb'),
];

export const SAMPLE_CONFIG: PlannerPublicConfig = {
  displayName: 'Sample Bathrooms',
  logoUrl: null,
  primaryColor: null,
  rendersEnabled: false,
  consentText: 'I agree to Sample Bathrooms contacting me about this design.',
};

/** How long a mock render takes; a prompt holding "limit" answers 429, one holding "fail" fails. */
export const MOCK_RENDER_MS = 1500;

const mockState: { picture: string; jobs: Map<string, { render: PlannerRender; readyAt: number; fail: boolean }> } = {
  picture: '',
  jobs: new Map(),
};

function heroPictureUrl(blob: Blob | undefined): string {
  if (!blob || typeof URL.createObjectURL !== 'function') return '';
  return URL.createObjectURL(blob);
}

function mockRender(jobId: string): PlannerRenderResult {
  const job = mockState.jobs.get(jobId);
  if (!job) return { ok: false, kind: 'gone' };
  if (Date.now() < job.readyAt) return { ok: true, render: { ...job.render, status: 'running' } };
  if (job.fail) {
    return {
      ok: true,
      render: { ...job.render, status: 'failed', error: { code: 'render_failed', message: 'The picture could not be made.' } },
    };
  }
  const expiresAt = new Date(Date.now() + 3600_000).toISOString();
  return {
    ok: true,
    render: {
      ...job.render,
      status: 'succeeded',
      files: [
        { role: 'before', url: mockState.picture, expiresAt },
        { role: 'render', url: mockState.picture, expiresAt },
      ],
    },
  };
}

export const mockPlannerPublicService: PlannerPublicService = {
  async config(company) {
    return company === 'missing' ? null : SAMPLE_CONFIG;
  },
  async catalogue(): Promise<PlannerCatalogue> {
    const seen = new Map<string, { code: string; name: string; displayOrder: number | null }>();
    for (const p of SAMPLE_PRODUCTS) {
      if (!seen.has(p.categoryCode)) seen.set(p.categoryCode, { code: p.categoryCode, name: p.categoryName, displayOrder: seen.size });
    }
    return { products: SAMPLE_PRODUCTS, categories: Array.from(seen.values()) };
  },
  async saveDesign(company, _input, edit, captures = null) {
    const hero = captures?.find((c) => c.name === 'hero');
    if (hero) mockState.picture = heroPictureUrl(hero.scene);
    const designId = edit?.designId ?? 'dsn_sample';
    return {
      ok: true,
      saved: {
        designId,
        revision: edit ? 2 : 1,
        editToken: edit?.editToken ?? 'sample-token',
        shareUrl: `/p/${company}/planner?design=${designId}`,
      },
    };
  },
  async design() {
    return null;
  },
  async startRender(_company, _edit, input) {
    if (input.prompt.includes('limit')) return { ok: false, kind: 'limit' };
    const jobId = `job_mock_${mockState.jobs.size + 1}`;
    const render: PlannerRender = {
      jobId,
      status: 'queued',
      view: input.view,
      revision: 1,
      prompt: input.prompt,
      files: [],
      products: [],
      error: null,
    };
    mockState.jobs.set(jobId, { render, readyAt: Date.now() + MOCK_RENDER_MS, fail: input.prompt.includes('fail') });
    return { ok: true, render };
  },
  async render(_company, _edit, jobId) {
    return mockRender(jobId);
  },
};
