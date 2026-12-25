import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Planner3dSettingsForm, capError, formatUsd } from './planner3d-settings-form';
import type { Planner3dSettings } from '@/types/planner3d';
import { ApiError } from '@/lib/api-client';

const getSettings = vi.fn();
const updateSettings = vi.fn();
vi.mock('@/services/planner3d-service', () => ({
  planner3dService: {
    getSettings: (...a: unknown[]) => getSettings(...a),
    updateSettings: (...a: unknown[]) => updateSettings(...a),
  },
}));
const getPrefs = vi.fn();
const savePrefs = vi.fn();
vi.mock('@/services/preferences-service', () => ({
  preferencesService: {
    get: (...a: unknown[]) => getPrefs(...a),
    save: (...a: unknown[]) => savePrefs(...a),
  },
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('next/link', () => ({
  default: ({ href, children, className }: { href: string; children: React.ReactNode; className?: string }) => (
    <a href={href} className={className}>
      {children}
    </a>
  ),
}));

const BASE: Planner3dSettings = {
  modelEngine: 'claude',
  anthropicConnectionId: 'c1',
  anthropicConnectionName: 'Eval key',
  jobCapUsd: 2,
  monthlyCapUsd: 50,
  spentThisMonthUsd: 1.2,
  connections: [{ id: 'c1', name: 'Eval key' }],
  publicPlannerEnabled: false,
  publicRendersPerDesign: 3,
  publicDailyRenders: 20,
  stubRendersOnPublicPage: false,
  workerConfigured: false,
  plannerCode: null,
  studioStaffEnabled: false,
  studioPublicEnabled: false,
  studioDailyStarts: 200,
  studioHourlyStarts: 30,
  studioPicturesEnabled: false,
  geminiConnectionId: null,
  geminiConnections: [{ id: 'g1', name: 'Gemini A' }],
  picturesThisMonth: 0,
  picturesSpentThisMonthUsd: 0,
};

beforeEach(() => {
  vi.clearAllMocks();
  getSettings.mockResolvedValue(BASE);
  getPrefs.mockResolvedValue(null);
  updateSettings.mockImplementation(async (b: Record<string, unknown>) => ({ ...BASE, ...b }));
});

describe('capError', () => {
  it('accepts money and refuses the rest', () => {
    expect(capError('2')).toBeNull();
    expect(capError('50.00')).toBeNull();
    expect(capError('')).toBe('Enter an amount.');
    expect(capError('0')).toBe('Enter an amount above 0.');
    expect(capError('1.234')).toBe('Use at most 2 decimal places.');
    expect(capError('20000')).toBe('Enter an amount up to 10,000.');
  });
  it('formats unknown money as -', () => {
    expect(formatUsd(1.2)).toBe('US$ 1.20');
    expect(formatUsd(null)).toBe('-');
  });
});

describe('Planner3dSettingsForm', () => {
  it('shows the saved settings and the month spend', async () => {
    render(<Planner3dSettingsForm />);
    expect(await screen.findByDisplayValue('2.00')).toBeTruthy();
    expect(screen.getByDisplayValue('50.00')).toBeTruthy();
    expect(screen.getByText('US$ 1.20')).toBeTruthy();
  });

  it('keeps an emptied number field empty and checks it only on Save', async () => {
    render(<Planner3dSettingsForm />);
    const job = (await screen.findByDisplayValue('2.00')) as HTMLInputElement;
    fireEvent.change(job, { target: { value: '' } });
    expect(job.value).toBe('');
    expect(screen.queryByText('Enter an amount.')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    expect(await screen.findByText('Enter an amount.')).toBeTruthy();
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it.each([
    ['Renders per day', '20', 'Enter a whole number from 0 to 10,000.'],
    ['Renders per design', '3', 'Enter a whole number from 0 to 100.'],
    ['Spend cap per job (US$)', '2.00', 'Enter an amount.'],
    ['Monthly spend cap (US$)', '50.00', 'Enter an amount.'],
  ])('%s: the saved value typed back clears the error, and only that one (F958)', async (_, saved, message) => {
    render(<Planner3dSettingsForm />);
    const field = await screen.findByDisplayValue(saved);
    const other = screen.getByDisplayValue(saved === '50.00' ? '2.00' : '50.00');
    fireEvent.change(field, { target: { value: '' } });
    fireEvent.change(other, { target: { value: '0' } });
    const save = screen.getByRole('button', { name: 'Save settings' });
    fireEvent.click(save);
    expect(await screen.findByText(message)).toBeTruthy();
    fireEvent.change(field, { target: { value: saved } });
    expect(screen.queryByText(message)).toBeNull();
    expect(field).toHaveAttribute('aria-invalid', 'false');
    expect(screen.getByText('Enter an amount above 0.')).toBeTruthy();
    expect(save).toBeEnabled();
  });

  it('saves the caps as numbers', async () => {
    render(<Planner3dSettingsForm />);
    const monthly = await screen.findByDisplayValue('50.00');
    fireEvent.change(monthly, { target: { value: '80' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        modelEngine: 'claude',
        anthropicConnectionId: 'c1',
        jobCapUsd: 2,
        monthlyCapUsd: 80,
        publicPlannerEnabled: false,
        publicRendersPerDesign: 3,
        publicDailyRenders: 20,
        studioDailyStarts: 200,
        studioHourlyStarts: 30,
      }),
    );
    expect(await screen.findByDisplayValue('80.00')).toBeTruthy();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save settings' })).toBeDisabled());
  });

  it('saves how many designs the public designer page may start per day, and refuses a part number', async () => {
    render(<Planner3dSettingsForm />);
    const starts = await screen.findByRole('textbox', { name: 'Public designs per day' });
    expect(starts).toHaveValue('200');
    fireEvent.change(starts, { target: { value: '1.5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    expect(await screen.findByText('Enter a whole number from 0 to 10,000.')).toBeTruthy();
    expect(updateSettings).not.toHaveBeenCalled();
    fireEvent.change(starts, { target: { value: '40' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() => expect(updateSettings).toHaveBeenCalledWith(expect.objectContaining({ studioDailyStarts: 40 })));
  });

  it('saves how many designs one connection may start per hour, from 1 to 1,000', async () => {
    render(<Planner3dSettingsForm />);
    const starts = await screen.findByRole('textbox', { name: 'Public designs per hour, per connection' });
    expect(starts).toHaveValue('30');
    for (const bad of ['0', '1001', '']) {
      fireEvent.change(starts, { target: { value: bad } });
      fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
      expect(await screen.findByText('Enter a whole number from 1 to 1,000.')).toBeTruthy();
    }
    expect(updateSettings).not.toHaveBeenCalled();
    fireEvent.change(starts, { target: { value: '40' } });
    expect(screen.queryByText('Enter a whole number from 1 to 1,000.')).toBeNull(); // typing clears the error
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() => expect(updateSettings).toHaveBeenCalledWith(expect.objectContaining({ studioHourlyStarts: 40 })));
  });

  it('shows the public planner switch OFF and saves it at once with the saved values', async () => {
    render(<Planner3dSettingsForm />);
    const monthly = await screen.findByDisplayValue('50.00');
    fireEvent.change(monthly, { target: { value: '80' } }); // an unsaved draft is never sent by the switch
    const toggle = screen.getByRole('switch', { name: 'Public bathroom planner' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    fireEvent.click(toggle);
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        modelEngine: 'claude',
        anthropicConnectionId: 'c1',
        jobCapUsd: 2,
        monthlyCapUsd: 50,
        publicPlannerEnabled: true,
      }),
    );
    expect((screen.getByDisplayValue('80') as HTMLInputElement).value).toBe('80');
  });

  it.each([
    ['Designer for sales staff', 'studioStaffEnabled'],
    ['Public designer page', 'studioPublicEnabled'],
  ])('shows the %s switch OFF and saves only it, at once', async (name, field) => {
    render(<Planner3dSettingsForm />);
    const monthly = await screen.findByDisplayValue('50.00');
    fireEvent.change(monthly, { target: { value: '80' } });
    const toggle = screen.getByRole('switch', { name });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    fireEvent.click(toggle);
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        modelEngine: 'claude',
        anthropicConnectionId: 'c1',
        jobCapUsd: 2,
        monthlyCapUsd: 50,
        publicPlannerEnabled: false,
        [field]: true,
      }),
    );
    await waitFor(() =>
      expect(screen.getByRole('switch', { name }).getAttribute('aria-checked')).toBe('true'),
    );
  });

  it('shows the render limits and saves them as whole numbers (PLANNER-3D-PUB-S5)', async () => {
    render(<Planner3dSettingsForm />);
    const perDesign = (await screen.findByRole('textbox', { name: 'Renders per design' })) as HTMLInputElement;
    const perDay = screen.getByRole('textbox', { name: 'Renders per day' }) as HTMLInputElement;
    expect(perDesign.value).toBe('3');
    expect(perDay.value).toBe('20');
    fireEvent.change(perDesign, { target: { value: '5' } });
    fireEvent.change(perDay, { target: { value: '40' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith(expect.objectContaining({ publicRendersPerDesign: 5, publicDailyRenders: 40 })),
    );
  });

  it('refuses a render limit outside 0 to 100 next to the field, only on Save', async () => {
    render(<Planner3dSettingsForm />);
    const perDesign = await screen.findByRole('textbox', { name: 'Renders per design' });
    fireEvent.change(perDesign, { target: { value: '' } });
    expect((perDesign as HTMLInputElement).value).toBe('');
    fireEvent.change(perDesign, { target: { value: '101' } });
    expect(screen.queryByText('Enter a whole number from 0 to 100.')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    expect(await screen.findByText('Enter a whole number from 0 to 100.')).toBeTruthy();
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it('saves the sample renders switch at once with the saved values', async () => {
    render(<Planner3dSettingsForm />);
    const toggle = await screen.findByRole('switch', { name: 'Sample renders on the public page' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    fireEvent.click(toggle);
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        modelEngine: 'claude',
        anthropicConnectionId: 'c1',
        jobCapUsd: 2,
        monthlyCapUsd: 50,
        publicPlannerEnabled: false,
        stubRendersOnPublicPage: true,
      }),
    );
  });

  it('hides the sample renders switch when a worker is configured (it would do nothing)', async () => {
    getSettings.mockResolvedValue({ ...BASE, workerConfigured: true });
    render(<Planner3dSettingsForm />);
    await screen.findByText('Spent this month');
    expect(screen.queryByRole('switch', { name: 'Sample renders on the public page' })).not.toBeInTheDocument();
    expect(screen.queryByText('Sample renders on the public page')).not.toBeInTheDocument();
  });

  it('lets a tenant with no Anthropic connection turn the public planner on', async () => {
    getSettings.mockResolvedValue({ ...BASE, anthropicConnectionId: null, anthropicConnectionName: null, connections: [] });
    render(<Planner3dSettingsForm />);
    fireEvent.click(await screen.findByRole('switch', { name: 'Public bathroom planner' }));
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith(expect.objectContaining({ anthropicConnectionId: null, publicPlannerEnabled: true })),
    );
  });

  it('warns when Claude has no Anthropic connection to pick', async () => {
    getSettings.mockResolvedValue({ ...BASE, anthropicConnectionId: null, anthropicConnectionName: null, connections: [] });
    render(<Planner3dSettingsForm />);
    expect(await screen.findByText('No Anthropic connection yet.', { exact: false })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Add one in Integrations' }).getAttribute('href')).toBe('/settings/integrations');
  });

  it('offers Try again when loading fails', async () => {
    getSettings.mockRejectedValueOnce(new Error('boom'));
    render(<Planner3dSettingsForm />);
    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    expect(await screen.findByDisplayValue('2.00')).toBeTruthy();
  });
});

describe('Model engine', () => {
  it('offers Claude only (the GPU worker engine is dropped)', async () => {
    const { PLANNER3D_ENGINE_LABELS } = await import('@/types/planner3d');
    expect(Object.values(PLANNER3D_ENGINE_LABELS)).toEqual(['Claude']);
  });
});

describe('3D Planner scheduled tasks source', () => {
  it('Run now needs the platform key: tenants see the list only (FOSS-28)', async () => {
    const { PLANNER3D_TASK_SOURCE } = await import('@/hooks/use-planner3d');
    expect(PLANNER3D_TASK_SOURCE.managePermission).toBe('tenants.manage_modules');
    expect(PLANNER3D_TASK_SOURCE.viewKey).toBe('planner3d.scheduled-tasks');
  });
});

describe('Planner link code (PLANNER-CODE-SETTING)', () => {
  it('shows the saved code next to the public planner switch', async () => {
    getSettings.mockResolvedValue({ ...BASE, plannerCode: 'SRT' });
    render(<Planner3dSettingsForm />);
    const field = (await screen.findByRole('textbox', { name: 'Planner link code' })) as HTMLInputElement;
    expect(field.value).toBe('SRT');
  });

  it('saves the code with the settings', async () => {
    render(<Planner3dSettingsForm />);
    const field = await screen.findByRole('textbox', { name: 'Planner link code' });
    fireEvent.change(field, { target: { value: 'SRT' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith(expect.objectContaining({ plannerCode: 'SRT', jobCapUsd: 2 })),
    );
  });

  it('lets a tenant with no Anthropic connection save only the code, with the saved values of the rest', async () => {
    getSettings.mockResolvedValue({ ...BASE, anthropicConnectionId: null, anthropicConnectionName: null, connections: [] });
    render(<Planner3dSettingsForm />);
    const field = await screen.findByRole('textbox', { name: 'Planner link code' });
    fireEvent.change(field, { target: { value: 'SRT' } });
    const save = screen.getByRole('button', { name: 'Save settings' });
    expect(save).not.toBeDisabled();
    fireEvent.click(save);
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        modelEngine: 'claude',
        anthropicConnectionId: null,
        jobCapUsd: 2,
        monthlyCapUsd: 50,
        publicPlannerEnabled: false,
        plannerCode: 'SRT',
      }),
    );
  });

  it('shows a taken code next to the field', async () => {
    updateSettings.mockRejectedValue(
      new ApiError('This code is already registered.', 409, null, undefined, 'code'),
    );
    render(<Planner3dSettingsForm />);
    fireEvent.change(await screen.findByRole('textbox', { name: 'Planner link code' }), { target: { value: 'SRT' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }));
    expect(await screen.findByText('This code is already registered.')).toBeTruthy();
  });
});

describe('AI room pictures (DESIGNER-3D-AI-RENDER)', () => {
  const STAFF = { ...BASE, studioStaffEnabled: true };

  it('is not offered while the designer is off for sales staff', async () => {
    render(<Planner3dSettingsForm />);
    await screen.findByDisplayValue('2.00');
    expect(screen.queryByRole('switch', { name: 'AI room pictures' })).toBeNull();
  });

  it('cannot be turned on before a Gemini connection is chosen', async () => {
    getSettings.mockResolvedValue(STAFF);
    render(<Planner3dSettingsForm />);
    expect(await screen.findByRole('switch', { name: 'AI room pictures' })).toBeDisabled();
    expect(screen.getByRole('combobox', { name: 'Gemini connection' })).toBeTruthy();
  });

  it('points to Integrations when the workspace has no Gemini connection', async () => {
    getSettings.mockResolvedValue({ ...STAFF, geminiConnections: [] });
    render(<Planner3dSettingsForm />);
    expect(await screen.findByText('No Gemini connection yet.')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Add one' });
    expect(link).toHaveAttribute('href', '/settings/integrations');
    expect(link.className).toContain('pointer-coarse:after:min-h-11');
    // One notice at a time: the warning, not the "New:" line under it as well.
    expect(getPrefs).not.toHaveBeenCalled();
  });

  it('turns on at once with the saved values of the rest', async () => {
    getSettings.mockResolvedValue({ ...STAFF, geminiConnectionId: 'g1' });
    render(<Planner3dSettingsForm />);
    fireEvent.click(await screen.findByRole('switch', { name: 'AI room pictures' }));
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        modelEngine: 'claude',
        anthropicConnectionId: 'c1',
        jobCapUsd: 2,
        monthlyCapUsd: 50,
        publicPlannerEnabled: false,
        studioPicturesEnabled: true,
      }),
    );
  });

  it('can always be turned off, and shows the month count and cost', async () => {
    getSettings.mockResolvedValue({
      ...STAFF,
      studioPicturesEnabled: true,
      geminiConnections: [],
      picturesThisMonth: 3,
      picturesSpentThisMonthUsd: 0.17,
    });
    render(<Planner3dSettingsForm />);
    expect(await screen.findByRole('switch', { name: 'AI room pictures' })).toBeEnabled();
    expect(screen.getByText('AI pictures this month')).toBeTruthy();
    expect(screen.getByText('3')).toBeTruthy();
    expect(screen.getByText('AI picture cost this month (estimate)')).toBeTruthy();
    expect(screen.getByText('US$ 0.17')).toBeTruthy();
  });

  it('lets a long connection name wrap in the closed picker instead of cutting it', async () => {
    getSettings.mockResolvedValue({ ...STAFF, geminiConnectionId: 'g1' });
    render(<Planner3dSettingsForm />);
    const picker = await screen.findByRole('combobox', { name: 'Gemini connection' });
    expect(picker.className).toContain('h-auto');
    expect(picker.className).toContain('[&>span]:whitespace-normal');
  });

  it('locks the connection picker while a choice is being saved', async () => {
    getSettings.mockResolvedValue({ ...STAFF, geminiConnectionId: 'g1' });
    updateSettings.mockReturnValue(new Promise(() => undefined));
    render(<Planner3dSettingsForm />);
    fireEvent.click(await screen.findByRole('switch', { name: 'AI room pictures' }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Gemini connection' })).toBeDisabled());
  });

  it('says once what is new, and remembers the close for this person', async () => {
    getSettings.mockResolvedValue(STAFF);
    render(<Planner3dSettingsForm />);
    expect(await screen.findByText('New: AI room pictures.')).toBeTruthy();
    const dismiss = screen.getByRole('button', { name: 'Dismiss' });
    expect(dismiss.className).toContain('pointer-coarse:after:min-h-11');
    fireEvent.click(dismiss);
    expect(screen.queryByText('New: AI room pictures.')).toBeNull();
    expect(savePrefs).toHaveBeenCalledWith('hint-planner3d-ai-pictures', { order: [], widths: {}, hidden: ['closed'] });
  });

  it('does not show the closed hint again', async () => {
    getSettings.mockResolvedValue(STAFF);
    getPrefs.mockResolvedValue({ order: [], widths: {}, hidden: ['closed'] });
    render(<Planner3dSettingsForm />);
    await screen.findByRole('switch', { name: 'AI room pictures' });
    await waitFor(() => expect(getPrefs).toHaveBeenCalledWith('hint-planner3d-ai-pictures'));
    expect(screen.queryByText('New: AI room pictures.')).toBeNull();
  });
});
