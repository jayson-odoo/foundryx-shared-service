import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useEffect } from 'react';
import { SAMPLE_CONFIG, mockPlannerPublicService } from '@/services/planner-public-service.mock';
import type { SceneCapture } from '@/lib/planner3d/capture';
import type { PlannerViewCapture } from '@/types/planner3d-public';

const sceneMode: { capture: SceneCapture | null } = { capture: null };

vi.mock('next/dynamic', () => ({
  default: () =>
    function SceneStub({ onCaptureReady }: { onCaptureReady?: (c: SceneCapture | null) => void }) {
      useEffect(() => {
        onCaptureReady?.(sceneMode.capture);
        return () => onCaptureReady?.(null);
      }, [onCaptureReady]);
      return <div data-testid="planner-scene" />;
    },
}));
vi.mock('@/lib/toast', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

import { PlannerWorkspace } from './planner-app';

const png = () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' });
const views: PlannerViewCapture[] = ['hero', 'top', 'current'].map((name) => ({
  name: name as PlannerViewCapture['name'],
  maskColours: {},
  scene: png(),
  depth: png(),
  mask: png(),
}));
const saved = { designId: 'dsn_a', revision: 1, editToken: 'tok', shareUrl: 'https://planner.example/p/acme/planner?design=dsn_a' };

async function saveFlow(rendersEnabled: boolean, svc: typeof mockPlannerPublicService) {
  const cat = await mockPlannerPublicService.catalogue('acme');
  render(
    <PlannerWorkspace
      company="acme"
      config={{ ...SAMPLE_CONFIG, rendersEnabled }}
      products={cat.products}
      categories={cat.categories}
      service={svc}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
  fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
  const dialog = screen.getByRole('dialog', { name: 'Save your design' });
  fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
  fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '+60120000000' } });
  fireEvent.click(within(dialog).getByRole('checkbox'));
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  });
  await within(dialog).findByLabelText('Your design link');
  return dialog;
}

describe('captures at Save and the render block', () => {
  beforeEach(() => {
    window.localStorage.clear();
    URL.createObjectURL = vi.fn(() => 'blob:hero');
    URL.revokeObjectURL = vi.fn();
  });
  afterEach(() => {
    sceneMode.capture = null;
  });

  it('sends the scene captures with the Save and shows 6a when renders are on', async () => {
    sceneMode.capture = vi.fn(async () => views);
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    const dialog = await saveFlow(true, svc);
    expect(sceneMode.capture).toHaveBeenCalledTimes(1);
    expect(svc.saveDesign.mock.calls[0][3]).toBe(views);
    expect(within(dialog).getByLabelText('Change the look')).toBeInTheDocument();
    expect(within(dialog).getByRole('img', { name: 'Your design' })).toHaveAttribute('src', 'blob:hero');
    expect(within(dialog).getByRole('button', { name: 'Render' })).toBeInTheDocument();
  });

  it('renders off: the success state is unchanged', async () => {
    sceneMode.capture = vi.fn(async () => views);
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    const dialog = await saveFlow(false, svc);
    expect(within(dialog).queryByLabelText('Change the look')).not.toBeInTheDocument();
    // Renders off: no pictures are drawn and the Save is plain JSON.
    expect(sceneMode.capture).not.toHaveBeenCalled();
    expect(svc.saveDesign.mock.calls[0][3]).toBeNull();
  });

  it('a failed capture never stops the Save: it goes as plain JSON', async () => {
    sceneMode.capture = vi.fn(async () => {
      throw new Error('no webgl');
    });
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    const dialog = await saveFlow(true, svc);
    expect(svc.saveDesign.mock.calls[0][3]).toBeNull();
    expect(within(dialog).queryByLabelText('Change the look')).not.toBeInTheDocument();
  });

  it('refused captures: the design is saved again without them', async () => {
    sceneMode.capture = vi.fn(async () => views);
    const svc = {
      ...mockPlannerPublicService,
      saveDesign: vi
        .fn()
        .mockResolvedValueOnce({ ok: false, kind: 'fields', fields: ['captures'] })
        .mockResolvedValueOnce({ ok: true, saved }),
    };
    const dialog = await saveFlow(true, svc);
    expect(svc.saveDesign).toHaveBeenCalledTimes(2);
    expect(svc.saveDesign.mock.calls[1][3]).toBeNull();
    expect(within(dialog).queryByLabelText('Change the look')).not.toBeInTheDocument();
  });

  it('renders the saved design with its edit key', async () => {
    sceneMode.capture = vi.fn(async () => views);
    const svc = {
      ...mockPlannerPublicService,
      saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }),
      startRender: vi.fn().mockResolvedValue({ ok: false, kind: 'limit' }),
    };
    const dialog = await saveFlow(true, svc);
    fireEvent.change(within(dialog).getByLabelText('Change the look'), { target: { value: 'warmer lighting' } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: 'Render' }));
    });
    expect(svc.startRender).toHaveBeenCalledWith('acme', { designId: 'dsn_a', editToken: 'tok' }, { view: 'hero', prompt: 'warmer lighting' });
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('No more pictures for this design right now.');
  });
});
