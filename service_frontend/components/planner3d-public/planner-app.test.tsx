import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { SAMPLE_CONFIG, SAMPLE_PRODUCTS, mockPlannerPublicService } from '@/services/planner-public-service.mock';

vi.mock('next/dynamic', () => ({
  default: () =>
    function SceneStub() {
      return <div data-testid="planner-scene" />;
    },
}));
vi.mock('@/lib/toast', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

import { toast } from '@/lib/toast';
import { PlannerWorkspace, REFUSAL_TOAST, REFUSAL_TOASTER } from './planner-app';
import { RoomPlan, nearestWallAt } from './room-plan';
import { parseMetres } from './room-size-step';
import { emptyDesign } from '@/lib/planner3d/room';

async function catalogue() {
  return mockPlannerPublicService.catalogue('acme');
}

describe('public planner steps', () => {
  beforeEach(() => window.localStorage.clear());

  it('walks room size, door and window, then places and undoes a product', async () => {
    const cat = await catalogue();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);

    fireEvent.click(screen.getByRole('button', { name: /Medium/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(screen.getByRole('button', { name: 'Door' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(screen.getByTestId('planner-scene')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    const list = screen.getByRole('region', { name: 'In your room' });
    expect(within(list).getByText('Sample basin cabinet 800')).toBeInTheDocument();
    expect(within(list).getAllByText('MYR 1,450.00').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(screen.queryByRole('region', { name: 'In your room' })).not.toBeInTheDocument();
  });

  it('shows "-" for a product with no price', async () => {
    const cat = await catalogue();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    const tall = screen.getByRole('button', { name: 'Add Sample tall cabinet' });
    expect(within(tall).getByText('-')).toBeInTheDocument();
  });

  it('offers Swap only when another product of the same kind exists', async () => {
    const cat = await catalogue();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample bathtub' }));
    expect(screen.getByRole('button', { name: 'Swap' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    expect(screen.getByRole('button', { name: 'Swap' })).toBeEnabled();
  });

  it('filters the rail by category and by search on name and code', async () => {
    const cat = await catalogue();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Mirrors' }));
    expect(screen.getAllByRole('button', { name: /^Add / })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'All' }));
    fireEvent.change(screen.getByLabelText('Search products'), { target: { value: 'smp-van' } });
    expect(screen.getAllByRole('button', { name: /^Add / })).toHaveLength(2);
  });

  it('keeps the design after a remount (browser only)', async () => {
    const cat = await catalogue();
    const first = render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample floor toilet' }));
    first.unmount();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    expect(within(screen.getByRole('region', { name: 'In your room' })).getByText('Sample floor toilet')).toBeInTheDocument();
  });

  it('a refused move goes to the planner toaster: bottom, lifted clear of the item bar, closes on its own (crew-pass 6b)', async () => {
    const cat = await catalogue();
    vi.mocked(toast.error).mockClear();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: /Small/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    for (let i = 0; i < 12; i += 1) fireEvent.click(screen.getByRole('button', { name: 'Add Sample bathtub' }));
    expect(toast.error).toHaveBeenCalledWith('No free space for this item', REFUSAL_TOAST);
    expect(REFUSAL_TOAST.toasterId).toBe(REFUSAL_TOASTER.id);
    expect(REFUSAL_TOAST.duration).toBeLessThanOrEqual(5000);
    expect(REFUSAL_TOASTER.position).toBe('bottom-center');
    // The Turn / Swap / Remove bar is 8 px off the bottom of the 3D view and about 54 px tall.
    expect(REFUSAL_TOASTER.offset.bottom).toBeGreaterThanOrEqual(72);
    expect(REFUSAL_TOASTER.mobileOffset.bottom).toBeGreaterThanOrEqual(72);
  });

  it('Suggest a layout fills the room in one step and one Undo takes it back (S2-AC-01/10/11)', async () => {
    const cat = await catalogue();
    vi.mocked(toast.error).mockClear();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: /Large/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.click(screen.getByRole('button', { name: 'Suggest a layout' }));
    const list = screen.getByRole('region', { name: 'In your room' });
    expect(within(list).getByText('Sample floor toilet')).toBeInTheDocument();
    expect(within(list).getByText('Sample basin cabinet 800')).toBeInTheDocument();
    expect(within(list).getByText('Sample mirror cabinet')).toBeInTheDocument();
    // One of each kind: the second basin cabinet is not added.
    expect(within(list).queryByText('Sample basin cabinet 600')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(screen.queryByRole('region', { name: 'In your room' })).not.toBeInTheDocument();
  });

  it('Suggest a layout names the kinds that did not fit, by name (S2-AC-12)', async () => {
    const cat = await catalogue();
    vi.mocked(toast.error).mockClear();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    fireEvent.click(screen.getByRole('button', { name: /Small/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.click(screen.getByRole('button', { name: 'Suggest a layout' }));
    expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/^No space for: .*Bathtubs/), REFUSAL_TOAST);
  });

  it('offers no Suggest a layout without products (S2-AC-02)', () => {
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={[]} categories={[]} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    expect(screen.queryByRole('button', { name: 'Suggest a layout' })).not.toBeInTheDocument();
  });

  it('never offers a product without a model (catalogue is pre-filtered)', () => {
    expect(SAMPLE_PRODUCTS.every((p) => p.modelUrl)).toBe(true);
  });
});

describe('room plan helpers', () => {
  it('picks the nearest wall for a tap', () => {
    const d = emptyDesign();
    expect(nearestWallAt(d, 1200, 50)).toEqual({ wall: 'north', alongMm: 1200 });
    expect(nearestWallAt(d, 2380, 900).wall).toBe('east');
  });

  it('parses typed metres and leaves an empty field empty', () => {
    expect(parseMetres('2,4')).toBe(2400);
    expect(Number.isNaN(parseMetres(''))).toBe(true);
  });

  it('renders the plan', () => {
    render(<RoomPlan design={emptyDesign()} label="Room plan" />);
    expect(screen.getByRole('img', { name: 'Room plan' })).toBeInTheDocument();
  });
});

describe('white-label', () => {
  it('never lets the platform name into the tab title', async () => {
    const { metadata } = await import('@/app/(public)/p/[company]/planner/page');
    expect(metadata.title).toEqual({ absolute: 'Bathroom planner' });
    const cat = await catalogue();
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} />);
    expect(document.title).toBe('Sample Bathrooms | Bathroom planner');
  });
});
