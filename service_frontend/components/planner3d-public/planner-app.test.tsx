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
    expect(toast.error).toHaveBeenCalledWith('No space for: Showers', REFUSAL_TOAST);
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

describe('save design (slice 3)', () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });
  const saved = { designId: 'dsn_abc', revision: 1, editToken: 'tok', shareUrl: 'https://planner.example/p/acme/planner?design=dsn_abc' };

  function service(result: unknown = { ok: true, saved }) {
    return { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue(result) };
  }

  async function open(svc = service()) {
    const cat = await catalogue();
    render(
      <PlannerWorkspace
        company="acme"
        config={SAMPLE_CONFIG}
        products={cat.products}
        categories={cat.categories}
        service={svc}
        plannerRef="K7QX2"
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    return svc;
  }

  it('Suggest a layout is the main button while empty; Save design once a product is in the room', async () => {
    await open();
    expect(screen.queryByRole('button', { name: 'Save design' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Suggest a layout' }).className).toContain('bg-primary');
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    expect(screen.getByRole('button', { name: 'Save design' }).className).toContain('bg-primary');
    expect(screen.getByRole('button', { name: 'Suggest a layout' }).className).not.toContain('bg-primary');
    expect(screen.queryByRole('button', { name: /quotation|showroom|Send to a salesperson/i })).not.toBeInTheDocument();
  });

  it('the dialog has Name, Mobile, Email and one empty consent tick naming the company', async () => {
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    const labels = within(dialog).getAllByRole('textbox').map((el) => el.getAttribute('aria-label') ?? el.id);
    expect(within(dialog).getByLabelText('Name')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Mobile')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Email')).toBeInTheDocument();
    expect(labels).toHaveLength(3);
    const ticks = within(dialog).getAllByRole('checkbox');
    expect(ticks).toHaveLength(1);
    expect(ticks[0]).not.toBeChecked();
    expect(within(dialog).getByText(SAMPLE_CONFIG.consentText)).toBeInTheDocument();
  });

  it('nothing is sent without the tick; errors sit next to the fields', async () => {
    const svc = await open();
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(svc.saveDesign).not.toHaveBeenCalled();
    expect(within(dialog).getByText('Enter your name')).toBeInTheDocument();
    expect(within(dialog).getByText('Enter your mobile number')).toBeInTheDocument();
    expect(within(dialog).getByText('Tick to agree')).toBeInTheDocument();
  });

  it('saves, then shows the design link and the priced list; saving again sends the token', async () => {
    const svc = await open();
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    let dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'Test Person' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '+60 12-000 0000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByLabelText('Your design link')).toHaveValue(saved.shareUrl);
    expect(within(dialog).getByRole('button', { name: 'Copy link' })).toBeInTheDocument();
    expect(within(dialog).getAllByText('MYR 1,450.00').length).toBeGreaterThan(0);
    const [company, input, edit] = svc.saveDesign.mock.calls[0];
    expect(company).toBe('acme');
    expect(edit).toBeNull();
    expect(input.ref).toBe('K7QX2');
    expect(input.person).toEqual({ name: 'Test Person', mobile: '+60 12-000 0000', email: '' });
    expect(input.lines).toEqual([expect.objectContaining({ productCode: 'SMP-VAN-80', quantity: 1 })]);
    expect(JSON.stringify(input)).not.toContain('1450');

    fireEvent.keyDown(dialog, { key: 'Escape' });
    fireEvent.click(await screen.findByRole('button', { name: 'Save design' }));
    dialog = screen.getByRole('dialog', { name: 'Save your design' });
    // The details are cleared after a Save (the next visitor of a shared tablet never sees them);
    // the same person typing them again updates the same design.
    expect(within(dialog).getByLabelText('Name')).toHaveValue('');
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'Test Person' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '+60 12-000 0000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await within(dialog).findByLabelText('Your design link');
    expect(svc.saveDesign.mock.calls[1][2]).toEqual({ designId: 'dsn_abc', editToken: 'tok' });
  });

  it('names products that left the catalogue and keeps the design', async () => {
    const svc = await open(service({ ok: false, kind: 'unavailable', codes: ['SMP-VAN-80'] }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '0120000000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText(/No longer available: Sample basin cabinet 800\. Remove from your room/)).toBeInTheDocument();
    expect(svc.saveDesign).toHaveBeenCalledTimes(1);
  });

  it('a failure shows Try again and the design stays', async () => {
    const svc = await open(service({ ok: false, kind: 'error' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '0120000000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    const again = await within(dialog).findByRole('button', { name: 'Try again' });
    svc.saveDesign.mockResolvedValueOnce({ ok: true, saved });
    fireEvent.click(again);
    expect(await within(dialog).findByLabelText('Your design link')).toHaveValue(saved.shareUrl);
  });

  it('a shared design opens on Products with its priced list; saving it makes a new design', async () => {
    const cat = await catalogue();
    const svc = service();
    const design = emptyDesign();
    const shared = {
      designId: 'dsn_other',
      ref: 'K7QX2',
      design: {
        ...design,
        items: [{ id: 'a', code: 'SMP-VAN-80', categoryCode: 'basins', alongMm: 800, depthMm: 460, heightMm: 850, mountMm: 0, x: 400, z: 230, rotation: 0 as const, wall: 'north' as const }],
      },
    };
    render(
      <PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} shared={shared} />,
    );
    const list = screen.getByRole('region', { name: 'In your room' });
    expect(within(list).getByText('Sample basin cabinet 800')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '0120000000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await within(dialog).findByLabelText('Your design link');
    expect(svc.saveDesign.mock.calls[0][2]).toBeNull();
    expect(svc.saveDesign.mock.calls[0][1].ref).toBe('K7QX2');
  });
});

describe('save design review round 1', () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  it('a share link never overwrites this browser\'s own design until the customer saves', async () => {
    const cat = await catalogue();
    window.localStorage.setItem('planner3d.public.design.acme', JSON.stringify(emptyDesign()));
    const before = window.localStorage.getItem('planner3d.public.design.acme');
    const shared = {
      designId: 'dsn_other',
      ref: null,
      design: {
        ...emptyDesign(),
        items: [{ id: 'a', code: 'SMP-VAN-80', categoryCode: 'basins', alongMm: 800, depthMm: 460, heightMm: 850, mountMm: 0, x: 400, z: 230, rotation: 0 as const, wall: 'north' as const }],
      },
    };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} shared={shared} />);
    expect(window.localStorage.getItem('planner3d.public.design.acme')).toBe(before);
  });

  it('a refused room size says what to fix, with no Try again', async () => {
    const cat = await catalogue();
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: false, kind: 'fields', fields: ['room'] }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '0120000000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText('Check the room size.')).toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
  });

  it('after Save the address bar holds the design link', async () => {
    const cat = await catalogue();
    const saved = { designId: 'dsn_new', revision: 1, editToken: 'tok', shareUrl: 'https://planner.example/p/acme/planner?design=dsn_new' };
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '0120000000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await within(dialog).findByLabelText('Your design link');
    expect(window.location.search).toBe('?design=dsn_new');
    expect(window.sessionStorage.getItem('planner3d.public.saved.acme')).toContain('dsn_new');
  });
});

describe('save design review round 2', () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });
  const saved = { designId: 'dsn_a', revision: 1, editToken: 'tok_a', shareUrl: 'https://planner.example/p/acme/planner?design=dsn_a' };
  const fill = (dialog: HTMLElement, name: string, mobile: string) => {
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: name } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: mobile } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  };

  it('another person saving on the same tablet makes a new design, never updates the earlier one', async () => {
    const cat = await catalogue();
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    let dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fill(dialog, 'First Visitor', '0120000001');
    await within(dialog).findByLabelText('Your design link');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    fireEvent.click(await screen.findByRole('button', { name: 'Save design' }));
    dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fill(dialog, 'Second Visitor', '0120000002');
    await within(dialog).findByLabelText('Your design link');
    expect(svc.saveDesign.mock.calls[1][2]).toBeNull();
  });

  it('after a Save the next visitor never sees the earlier details', async () => {
    const cat = await catalogue();
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    let dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Email'), { target: { value: 'first@example.com' } });
    fill(dialog, 'First Visitor', '0120000001');
    await within(dialog).findByLabelText('Your design link');
    expect(window.sessionStorage.getItem('planner3d.public.saved.acme')).toBe('dsn_a');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    fireEvent.click(await screen.findByRole('button', { name: 'Save design' }));
    dialog = screen.getByRole('dialog', { name: 'Save your design' });
    expect(within(dialog).getByLabelText('Name')).toHaveValue('');
    expect(within(dialog).getByLabelText('Mobile')).toHaveValue('');
    expect(within(dialog).getByLabelText('Email')).toHaveValue('');
  });

  it('after a reload the edit key alone never updates a design: Save makes a new one', async () => {
    window.sessionStorage.setItem('planner3d.public.saved.acme', 'dsn_a');
    const cat = await catalogue();
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: true, saved }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    fill(screen.getByRole('dialog', { name: 'Save your design' }), 'Second Visitor', '0120000002');
    await screen.findByLabelText('Your design link');
    expect(svc.saveDesign.mock.calls[0][2]).toBeNull();
  });

  it('reopening your own saved link keeps your edits in this browser', async () => {
    window.sessionStorage.setItem('planner3d.public.saved.acme', 'dsn_a');
    const cat = await catalogue();
    const shared = { designId: 'dsn_a', ref: null, design: emptyDesign() };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} shared={shared} />);
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    expect(window.localStorage.getItem('planner3d.public.design.acme')).toContain('SMP-VAN-80');
  });

  it('a refused product list with products in the room gives the plain reason, no Try again', async () => {
    const cat = await catalogue();
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: false, kind: 'fields', fields: ['lines'] }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fill(dialog, 'A', '0120000000');
    expect(await within(dialog).findByText('Your design could not be saved.')).toBeInTheDocument();
    expect(within(dialog).queryByText('Add a product to your room.')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
  });

  it('a product that left the catalogue and has no name gets the general sentence', async () => {
    const cat = await catalogue();
    const svc = { ...mockPlannerPublicService, saveDesign: vi.fn().mockResolvedValue({ ok: false, kind: 'unavailable', codes: ['GONE-1'] }) };
    render(<PlannerWorkspace company="acme" config={SAMPLE_CONFIG} products={cat.products} categories={cat.categories} service={svc} />);
    fireEvent.click(screen.getByRole('button', { name: '3.Products' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Sample basin cabinet 800' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save design' }));
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fill(dialog, 'A', '0120000000');
    expect(await within(dialog).findByText('Some products are no longer available. Remove them from your room and save again.')).toBeInTheDocument();
  });
});
