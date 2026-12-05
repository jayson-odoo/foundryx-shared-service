'use client';

/**
 * The public bathroom planner (PLANNER-3D-PUBLIC-S1): no sign-in, three steps,
 * one thing to do per step - Room size, Door and window, Products. The design
 * stays in this browser (no Save in slice 1). UI -> hook -> service.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { toast } from '@/lib/toast';
import { Toaster } from '@/components/ui/sonner';
import { AppWindow, DoorOpen, LayoutGrid, RotateCw, Replace, Save, Trash2, Undo2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { ClampedText } from '@/components/platform/clamped-text';
import { primaryBrandStyle } from '@/lib/board-brand';
import { usePlannerPublic, type PlannerSharedOpen } from '@/hooks/use-planner-public';
import { usePlannerSave } from '@/hooks/use-planner-save';
import { designLines, roomLines } from '@/lib/planner3d/save';
import type { SceneCapture } from '@/lib/planner3d/capture';
import { plannerPublicService, type PlannerPublicService } from '@/services/planner-public-service';
import { canUndo, record, startHistory, undo, type History } from '@/lib/planner3d/history';
import {
  addItem,
  canTurn,
  emptyDesign,
  openingFits,
  placeOpening,
  removeItem,
  resizeRoom,
  swapItem,
  turnItem,
  type Design,
  type OpeningKind,
} from '@/lib/planner3d/room';
import { loadDesign, loadOwnDesignId, saveDesign } from '@/lib/planner3d/storage';
import { suggestLayout } from '@/lib/planner3d/suggest';
import type {
  PlannerPerson,
  PlannerProduct,
  PlannerPublicConfig,
  PlannerSaveInput,
  PlannerViewCapture,
} from '@/types/planner3d-public';
import { ProductRail } from './product-rail';
import { RoomPlan } from './room-plan';
import { RoomSizeStep } from './room-size-step';
import { RoomList } from './room-list';
import { SwapDialog } from './swap-dialog';
import { PlannerStatus } from './planner-status';
import { SaveDialog } from './save-dialog';
import { RenderBlock } from './render-block';

const PlannerScene = dynamic(() => import('./planner-scene'), {
  ssr: false,
  loading: () => <div className="h-full w-full animate-pulse bg-muted" />,
});

export type PlannerStep = 'room' | 'openings' | 'products';

const STEPS: { key: PlannerStep; label: string }[] = [
  { key: 'room', label: 'Room size' },
  { key: 'openings', label: 'Door and window' },
  { key: 'products', label: 'Products' },
];

export interface PlannerAppProps {
  company: string;
  /** `?design=` of a share link (PLANNER-3D-PUB-S3). */
  designId?: string | null;
  /** `?ref=`: the planner code the page was opened with; sent with Save, never shown. */
  plannerRef?: string | null;
}

/**
 * A refused move. Unlike a real error it closes on its own and replaces the previous one. It goes to the
 * planner's own toaster at the bottom (Undo is at the top), lifted 72 px so it clears the Turn / Swap /
 * Remove bar that sits at the bottom of the 3D view on a laptop; the house toaster is left as it is.
 */
export const REFUSAL_TOASTER = {
  id: 'planner-refusal',
  position: 'bottom-center',
  offset: { bottom: 72 },
  mobileOffset: { bottom: 72 },
} as const;
export const REFUSAL_TOAST = { id: 'planner-refusal', toasterId: REFUSAL_TOASTER.id, duration: 4000 } as const;
function refuse(message: string) {
  toast.error(message, REFUSAL_TOAST);
}

export function PlannerApp({ company, designId = null, plannerRef = null }: PlannerAppProps) {
  const { load, retry } = usePlannerPublic(company, designId);
  if (load.status === 'loading') return <PlannerStatus kind="loading" />;
  if (load.status === 'notFound') return <PlannerStatus kind="notFound" />;
  if (load.status === 'error') return <PlannerStatus kind="error" onRetry={retry} />;
  return (
    <PlannerWorkspace
      company={company}
      config={load.config}
      products={load.catalogue.products}
      categories={load.catalogue.categories}
      shared={load.shared}
      plannerRef={plannerRef}
    />
  );
}

interface WorkspaceProps {
  company: string;
  config: PlannerPublicConfig;
  products: PlannerProduct[];
  categories: { code: string; name: string; displayOrder?: number | null }[];
  /** A saved design opened through its share link. */
  shared?: PlannerSharedOpen | null;
  plannerRef?: string | null;
  service?: PlannerPublicService;
}

const REF = /^[A-Za-z0-9_-]{1,64}$/;

let idCounter = 0;
function newItemId(): string {
  idCounter += 1;
  return `i${Date.now().toString(36)}${idCounter}`;
}

export function PlannerWorkspace({
  company,
  config,
  products,
  categories,
  shared = null,
  plannerRef = null,
  service = plannerPublicService,
}: WorkspaceProps) {
  const [history, setHistory] = useState<History<Design>>(() => startHistory(shared?.design ?? emptyDesign()));
  const [step, setStep] = useState<PlannerStep>(shared ? 'products' : 'room');
  const [saveOpen, setSaveOpen] = useState(false);
  // While a share link shows someone's saved design, this browser's own copy is left as it
  // is; once the customer saves (or the link is the one this tab saved), it is theirs again.
  const [viewingShared, setViewingShared] = useState(
    () => Boolean(shared) && loadOwnDesignId(company) !== shared?.designId,
  );
  const { save, editKey } = usePlannerSave(company, service);
  // The scene's capture function (S5): the Save draws its pictures from the 3D view.
  const capture = useRef<SceneCapture | null>(null);
  const onCaptureReady = useCallback((fn: SceneCapture | null) => {
    capture.current = fn;
  }, []);
  // The saved hero picture (object URL) shown in the render block after Save.
  const [savedPicture, setSavedPicture] = useState<string | null>(null);
  useEffect(
    () => () => {
      if (savedPicture) URL.revokeObjectURL(savedPicture);
    },
    [savedPicture],
  );
  // The link's own ref wins; a shared design keeps the ref it was saved with (contract 5.5).
  const ref = [plannerRef, shared?.ref].find((r): r is string => typeof r === 'string' && REF.test(r)) ?? null;
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [openingKind, setOpeningKind] = useState<OpeningKind>('door');
  const [swapOpen, setSwapOpen] = useState(false);
  const restored = useRef(false);
  const design = history.present;

  // Restore the browser copy once (client only; the server render has no storage).
  useEffect(() => {
    if (restored.current) return;
    restored.current = true;
    if (shared) return; // a share link shows the saved design, not this browser's copy
    const saved = loadDesign(company);
    if (saved) {
      setHistory(startHistory(saved));
      if (saved.items.length > 0) setStep('products');
    }
  }, [company, shared]);

  useEffect(() => {
    if (restored.current && !viewingShared) saveDesign(company, design);
  }, [company, design, viewingShared]);

  // The tab names the company (its display name, never its code), never the platform.
  useEffect(() => {
    if (config.displayName) document.title = `${config.displayName} | Bathroom planner`;
  }, [config.displayName]);

  const byCode = useMemo(() => new Map(products.map((p) => [p.code, p])), [products]);

  const commit = useCallback((next: Design) => setHistory((h) => record(h, next)), []);

  const onUndo = () => {
    setHistory((h) => undo(h));
    setSelectedId(null);
  };

  const onPlace = (product: PlannerProduct) => {
    const id = newItemId();
    const result = addItem(design, product, id);
    if (!result.placedId) {
      refuse('No free space for this item');
      return;
    }
    commit(result.design);
    setSelectedId(id);
  };

  const selected = design.items.find((i) => i.id === selectedId) ?? null;
  const selectedProduct = selected ? byCode.get(selected.code) : undefined;
  // Swap is offered only when another product of the same kind exists.
  const swapOptions = selectedProduct
    ? products.filter((p) => p.categoryCode === selectedProduct.categoryCode && p.code !== selectedProduct.code)
    : [];

  const onTurn = () => {
    if (!selected) return;
    const result = turnItem(design, selected.id);
    if (!result.ok) refuse('No room to turn here');
    else commit(result.design);
  };

  const onSwap = (product: PlannerProduct) => {
    setSwapOpen(false);
    if (!selected) return;
    const result = swapItem(design, selected.id, product);
    if (!result.ok) refuse('No free space for this item');
    else commit(result.design);
  };

  // Suggest a layout (S2): one of each kind, packed by the room rules; one Undo step; kinds that did not fit are named.
  const onSuggest = () => {
    const result = suggestLayout(design, products, categories, newItemId);
    if (result.addedIds.length === 0 && result.leftOut.length === 0) {
      refuse(design.items.length > 0 ? 'Your room already has one of each' : 'No free space for a layout');
      return;
    }
    if (result.addedIds.length === 0) {
      refuse('No free space for a layout');
      return;
    }
    commit(result.design);
    setSelectedId(null);
    if (result.leftOut.length > 0) {
      const names = new Map(products.map((p) => [p.categoryCode, p.categoryName]));
      for (const c of categories) names.set(c.code, c.name);
      refuse(`No space for: ${result.leftOut.map((code) => names.get(code)).join(', ')}`);
    }
  };

  const onRemove = () => {
    if (!selected) return;
    commit(removeItem(design, selected.id));
    setSelectedId(null);
  };

  const stepIndex = STEPS.findIndex((s) => s.key === step);
  const hasItems = design.items.length > 0;
  const lines = useMemo(() => roomLines(design, byCode), [design, byCode]);

  const onSave = async (person: PlannerPerson) => {
    const input: PlannerSaveInput = {
      ref,
      person,
      room: { shape: 'rectangle', ...design.room },
      lines: designLines(design),
      scene: design,
    };
    // A picture never stops a Save: no WebGL, a drawing error or refused captures = plain JSON.
    let captures: PlannerViewCapture[] | null = null;
    // Pictures are drawn only when the company has renders; else the Save is plain JSON.
    if (config.rendersEnabled && capture.current) {
      try {
        captures = await capture.current(design);
      } catch {
        captures = null;
      }
    }
    let result = await save(input, captures);
    if (captures && !result.ok && result.kind === 'fields' && result.fields.includes('captures')) {
      captures = null;
      result = await save(input, null);
    }
    if (result.ok) {
      setViewingShared(false);
      const hero = captures?.find((c) => c.name === 'hero');
      setSavedPicture(hero ? URL.createObjectURL(hero.scene) : null);
    }
    return result;
  };

  return (
    <div className="flex min-h-dvh min-w-0 flex-col bg-background lg:h-dvh" style={primaryBrandStyle(config.primaryColor)}>
      <header className="flex items-center gap-3 border-b border-border px-4 py-2">
        {config.logoUrl ? (
          <img src={config.logoUrl} alt={config.displayName} className="h-8 w-auto max-w-[140px] object-contain" />
        ) : (
          <ClampedText text={config.displayName} lines={1} className="min-w-0 text-sm font-semibold" />
        )}
        <nav aria-label="Steps" className="ms-auto hidden items-center gap-1 sm:flex">
          {STEPS.map((s, index) => (
            <Button
              key={s.key}
              variant={s.key === step ? 'secondary' : 'ghost'}
              size="lg"
              aria-current={s.key === step ? 'step' : undefined}
              onClick={() => setStep(s.key)}
            >
              <span className="tabular-nums">{index + 1}.</span>
              {s.label}
            </Button>
          ))}
        </nav>
        <Button
          variant="outline"
          size="lg"
          className="ms-auto sm:ms-2"
          onClick={onUndo}
          disabled={!canUndo(history)}
        >
          <Undo2 />
          Undo
        </Button>
      </header>
      <div className="flex items-center justify-between border-b border-border px-4 py-2 sm:hidden">
        <span className="text-sm font-medium">
          {stepIndex + 1} of {STEPS.length}: {STEPS[stepIndex].label}
        </span>
        {stepIndex > 0 && (
          <Button variant="ghost" size="lg" onClick={() => setStep(STEPS[stepIndex - 1].key)}>
            Back
          </Button>
        )}
      </div>

      {step === 'room' && (
        <RoomSizeStep
          design={design}
          onSize={(w, l) => commit(resizeRoom(design, w, l))}
          onNext={() => setStep('openings')}
        />
      )}

      {step === 'openings' && (
        <section className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 p-4">
          <div className="grid grid-cols-2 gap-2" role="group" aria-label="Door or window">
            {(['door', 'window'] as OpeningKind[]).map((kind) => (
              <Button
                key={kind}
                variant={openingKind === kind ? 'secondary' : 'outline'}
                size="lg"
                className="h-12"
                aria-pressed={openingKind === kind}
                onClick={() => setOpeningKind(kind)}
              >
                {kind === 'door' ? <DoorOpen /> : <AppWindow />}
                {kind === 'door' ? 'Door' : 'Window'}
              </Button>
            ))}
          </div>
          <div className="h-[52dvh] min-h-[240px] w-full rounded-lg border border-border p-2">
            <RoomPlan
              design={design}
              label={openingKind === 'door' ? 'Room plan: place the door' : 'Room plan: place the window'}
              onWallTap={(wall, along) => {
                if (!openingFits(design, openingKind, wall, along)) {
                  refuse('An item is in the way');
                  return;
                }
                commit(placeOpening(design, openingKind, wall, along));
              }}
            />
          </div>
          <Button variant="primary" size="lg" className="h-12 w-full sm:ms-auto sm:w-48" onClick={() => setStep('products')}>
            Next
          </Button>
        </section>
      )}

      {step === 'products' && (
        <section className="flex min-h-0 flex-1 flex-col lg:flex-row">
          <div className="relative h-[52dvh] min-h-[280px] w-full lg:h-auto lg:min-h-0 lg:flex-1">
            <PlannerScene
              design={design}
              products={byCode}
              selectedId={selectedId}
              onSelect={setSelectedId}
              onChange={commit}
              onCaptureReady={onCaptureReady}
            />
            {selected && (
              <div className="absolute inset-x-2 bottom-2 flex flex-wrap items-center justify-center gap-2">
                <div className="flex items-center gap-1 rounded-lg border border-border bg-background/95 p-1 shadow-sm">
                  <Button variant="ghost" size="lg" className="h-11" onClick={onTurn} disabled={!canTurn(selected)}>
                    <RotateCw />
                    Turn
                  </Button>
                  <Button
                    variant="ghost"
                    size="lg"
                    className="h-11"
                    onClick={() => setSwapOpen(true)}
                    disabled={swapOptions.length === 0}
                  >
                    <Replace />
                    Swap
                  </Button>
                  <Button variant="ghost" size="lg" className="h-11" onClick={onRemove}>
                    <Trash2 />
                    Remove
                  </Button>
                </div>
              </div>
            )}
          </div>
          <aside className="flex w-full flex-col border-t border-border lg:min-h-0 lg:w-[380px] lg:overflow-y-auto lg:border-s lg:border-t-0">
            {products.length > 0 && (
              <div className="shrink-0 px-3 pt-3">
                <Button variant={hasItems ? 'outline' : 'primary'} size="lg" className="h-12 w-full" onClick={onSuggest}>
                  <LayoutGrid />
                  Suggest a layout
                </Button>
              </div>
            )}
            <ProductRail products={products} categories={categories} onPlace={onPlace} />
            <RoomList design={design} byCode={byCode} selectedId={selectedId} onSelect={setSelectedId} />
            {hasItems && (
              <div className="shrink-0 px-3 pb-3">
                <Button variant="primary" size="lg" className="h-12 w-full" onClick={() => setSaveOpen(true)}>
                  <Save />
                  Save design
                </Button>
              </div>
            )}
          </aside>
        </section>
      )}

      <Toaster {...REFUSAL_TOASTER} />
      <SaveDialog
        open={saveOpen}
        onOpenChange={setSaveOpen}
        consentText={config.consentText}
        lines={lines}
        nameOf={(code) => byCode.get(code)?.name ?? null}
        onSave={onSave}
        renderBlock={
          config.rendersEnabled && savedPicture ? (
            <RenderBlock
              company={company}
              editKey={editKey}
              picture={savedPicture}
              lines={lines}
              nameOf={(code) => byCode.get(code)?.name ?? null}
              service={service}
            />
          ) : null
        }
      />
      {selected && selectedProduct && (
        <SwapDialog
          open={swapOpen}
          onOpenChange={setSwapOpen}
          current={selectedProduct}
          options={swapOptions}
          onPick={onSwap}
        />
      )}
    </div>
  );
}
