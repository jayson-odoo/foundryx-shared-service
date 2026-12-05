import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { mockPlannerPublicService } from '@/services/planner-public-service.mock';
import type { RoomLine } from '@/lib/planner3d/save';
import type { PlannerRender, PlannerRenderResult } from '@/types/planner3d-public';
import { RenderBlock } from './render-block';
import { SaveDialog } from './save-dialog';

const edit = { designId: 'dsn_a', editToken: 't' };
const lines: RoomLine[] = [
  { code: 'P1', name: 'Sample basin', quantity: 1, firstId: 'i1', amount: null, currency: null, available: true },
  { code: 'P2', name: 'Sample mirror', quantity: 2, firstId: 'i2', amount: null, currency: null, available: true },
];
const names = new Map([
  ['P1', 'Sample basin'],
  ['P2', 'Sample mirror'],
]);

function job(status: PlannerRender['status'], extra: Partial<PlannerRender> = {}): PlannerRender {
  return { jobId: 'job_1', status, view: 'hero', revision: 1, prompt: '', files: [], products: [], error: null, ...extra };
}

const succeeded = (prompt: string) =>
  job('succeeded', {
    prompt,
    files: [
      { role: 'before', url: 'https://files.example.invalid/before.png', expiresAt: 'x' },
      { role: 'render', url: 'https://files.example.invalid/render.png', expiresAt: 'x' },
    ],
    products: [{ productCode: 'P1', unchanged: true }],
  });

function svc(start: (prompt: string) => Promise<PlannerRenderResult>) {
  return {
    ...mockPlannerPublicService,
    startRender: vi.fn((_c: string, _e: typeof edit, input: { prompt: string }) => start(input.prompt)),
    render: vi.fn(),
  };
}

function block(service: ReturnType<typeof svc>) {
  return (
    <RenderBlock
      company="acme"
      editKey={edit}
      picture="blob:hero"
      service={service}
    />
  );
}

async function type(text: string) {
  fireEvent.change(screen.getByLabelText('Change the look'), { target: { value: text } });
}

describe('render after Save: frame 6a', () => {
  it('shows the label, the input, one filled Render button and the saved picture, no product list of its own', () => {
    render(block(svc(async () => ({ ok: true, render: succeeded('') }))));
    const input = screen.getByLabelText('Change the look');
    expect(input).toHaveAttribute('placeholder', 'e.g. warmer lighting, grey stone walls');
    const button = screen.getByRole('button', { name: 'Render' });
    expect(button.className).toContain('bg-primary');
    expect(screen.getByRole('img', { name: 'Your design' })).toHaveAttribute('src', 'blob:hero');
    // The products are ticked on the dialog's priced list, never a second list here.
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    expect(screen.queryByText('Sample basin')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
    expect(screen.queryByText(/Sample picture/)).not.toBeInTheDocument();
  });
});

describe('render after Save: phone layout', () => {
  it('stacks the input above a full-width button on a phone, side by side from sm up', () => {
    render(block(svc(async () => ({ ok: true, render: succeeded('') }))));
    const input = screen.getByLabelText('Change the look');
    const row = input.parentElement as HTMLElement;
    expect(row.className).toContain('flex-col');
    expect(row.className).toContain('sm:flex-row');
    expect(input.className).toContain('w-full');
    const button = screen.getByRole('button', { name: 'Render' });
    expect(button.parentElement).toBe(row);
    expect(button.className).toContain('w-full');
    expect(button.className).toContain('sm:w-auto');
  });
});

describe('render after Save: frame 6b', () => {
  it('keeps the text, shows chips per phrase, Render again, Before and After, no product list of its own', async () => {
    const service = svc(async (prompt) => ({ ok: true, render: succeeded(prompt) }));
    render(block(service));
    await type('warmer lighting, grey stone walls,');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Render' }));
    });
    expect(await screen.findByRole('button', { name: 'Render again' })).toBeInTheDocument();
    expect(screen.getByLabelText('Change the look')).toHaveValue('warmer lighting, grey stone walls,');
    expect(screen.getByText('warmer lighting')).toBeInTheDocument();
    expect(screen.getByText('grey stone walls')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Before' })).toHaveAttribute('src', 'https://files.example.invalid/before.png');
    expect(screen.getByRole('img', { name: 'After' })).toHaveAttribute('src', 'https://files.example.invalid/render.png');
    expect(screen.getByText('Before')).toBeInTheDocument();
    expect(screen.getByText('After')).toBeInTheDocument();
    expect(screen.queryByRole('img', { name: 'Your design' })).not.toBeInTheDocument();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    expect(screen.queryByText(/Sample picture|unchanged/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });

  it('busy while the picture is made; the 3D picture stays', async () => {
    let finish: (r: PlannerRenderResult) => void = () => undefined;
    const service = svc(() => new Promise<PlannerRenderResult>((resolve) => (finish = resolve)));
    render(block(service));
    await type('warmer lighting');
    fireEvent.click(screen.getByRole('button', { name: 'Render' }));
    const button = await screen.findByRole('button', { name: 'Render' });
    expect(button).toBeDisabled();
    expect(button.querySelector('.animate-spin')).not.toBeNull();
    expect(screen.getByRole('img', { name: 'Your design' })).toBeInTheDocument();
    await act(async () => finish({ ok: true, render: succeeded('warmer lighting') }));
    expect(await screen.findByRole('button', { name: 'Render again' })).toBeEnabled();
  });
});

describe('render after Save: errors', () => {
  it.each([
    [{ ok: false, kind: 'limit' } as const, 'No more pictures right now.'],
    [{ ok: true, render: job('failed', { error: { code: 'x', message: 'y' } }) } as const, 'The picture could not be made.'],
    [{ ok: false, kind: 'error' } as const, 'Something went wrong.'],
  ])('shows a plain message and Try again', async (result, message) => {
    const service = svc(async () => result as PlannerRenderResult);
    render(block(service));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Render' }));
    });
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    });
    expect(service.startRender).toHaveBeenCalledTimes(2);
  });

  it('hides the render block when the company has no renders', async () => {
    const service = svc(async () => ({ ok: false, kind: 'unavailable' }));
    const { container } = render(block(service));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Render' }));
    });
    expect(screen.queryByLabelText('Change the look')).not.toBeInTheDocument();
    expect(container).toBeEmptyDOMElement();
  });
});

describe('save dialog with the render block', () => {
  afterEach(() => vi.restoreAllMocks());
  const saved = { designId: 'dsn_a', revision: 1, editToken: 't', shareUrl: 'https://planner.example/p/acme/planner?design=dsn_a' };

  async function saveThrough(renderBlock: React.ReactNode) {
    render(
      <SaveDialog
        open
        onOpenChange={() => undefined}
        consentText="I agree."
        lines={lines}
        nameOf={() => null}
        onSave={async () => ({ ok: true, saved })}
        renderBlock={renderBlock}
      />,
    );
    const dialog = screen.getByRole('dialog', { name: 'Save your design' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(within(dialog).getByLabelText('Mobile'), { target: { value: '+60120000000' } });
    fireEvent.click(within(dialog).getByRole('checkbox'));
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    });
    return dialog;
  }

  it('with the render block the priced list rows carry green ticks (6a and 6b alike)', async () => {
    const service = svc(async (prompt) => ({ ok: true, render: succeeded(prompt) }));
    const dialog = await saveThrough(block(service));
    const ticked = () => {
      const priced = within(dialog).getByRole('region', { name: 'Priced list' });
      return within(priced)
        .getAllByRole('listitem')
        .map((li) => [li.textContent?.includes('Sample') ? li.querySelector('svg.text-success') !== null : null]);
    };
    expect(ticked()).toEqual([[true], [true]]);
    expect(within(dialog).getAllByRole('list')).toHaveLength(1);
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: 'Render' }));
    });
    expect(await within(dialog).findByRole('button', { name: 'Render again' })).toBeInTheDocument();
    expect(ticked()).toEqual([[true], [true]]);
    expect(within(dialog).getAllByRole('list')).toHaveLength(1);
  });

  it('shows the render block in the success state, with the link and the priced list', async () => {
    const dialog = await saveThrough(block(svc(async () => ({ ok: true, render: succeeded('') }))));
    expect(within(dialog).getByLabelText('Your design link')).toHaveValue(saved.shareUrl);
    expect(within(dialog).getByLabelText('Change the look')).toBeInTheDocument();
    expect(within(dialog).getByRole('region', { name: 'Priced list' })).toBeInTheDocument();
  });

  it('without a render block the success state is unchanged: the priced list has no ticks', async () => {
    const dialog = await saveThrough(null);
    expect(within(dialog).getByLabelText('Your design link')).toBeInTheDocument();
    expect(within(dialog).queryByLabelText('Change the look')).not.toBeInTheDocument();
    const priced = within(dialog).getByRole('region', { name: 'Priced list' });
    expect(priced.querySelectorAll('svg')).toHaveLength(0);
  });
});
