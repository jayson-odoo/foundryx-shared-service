/**
 * Mock for the public planner (frontend-first build, PLANNER-3D-PUBLIC-S1). The
 * real service is the wired boundary; this mock backs the component tests and
 * mirrors the backend's development sample catalogue (neutral sample models).
 */
import type { PlannerCatalogue, PlannerProduct, PlannerPublicConfig } from '@/types/planner3d-public';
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
  async saveDesign(company, _input, edit) {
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
};
