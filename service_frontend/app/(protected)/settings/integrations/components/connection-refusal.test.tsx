import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Form } from '@/components/ui/form';
import { ApiError } from '@/lib/api-client';
import type { Connection, IntegrationProvider } from '@/types/integration';
import { useConnectionForm } from './use-connection-form';

/** F585: a refused save says so beside the field, and takes the person there. F624: no raw type key. */
const { service, error, dismiss } = vi.hoisted(() => ({
  service: { providers: vi.fn(), get: vi.fn(), create: vi.fn(), update: vi.fn() },
  error: vi.fn(),
  dismiss: vi.fn(),
}));
vi.mock('@/services/integration-service', () => ({ integrationService: service }));
vi.mock('@/lib/toast', () => ({ toast: { error, dismiss, success: vi.fn(), fxDone: vi.fn() } }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDateTime: String }) }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/components/fx/pages/w4-templates/use-fx-actor', () => ({ useFxActor: () => 'x' }));
vi.mock('./use-connection-actions', () => ({ useConnectionActions: () => [] }));

const PROVIDER = {
  provider: 'fixture',
  type: 'google_forms',
  title: 'Fixture',
  testLabel: 'Test',
  testTarget: null,
  fields: [
    { key: 'host', label: 'Host', type: 'text', required: true, defaultValue: 'h' },
    { key: 'mode', label: 'Mode', type: 'select', required: true, defaultValue: 'a', options: [{ value: 'a', label: 'A' }] },
    { key: 'pageSize', label: 'Page size', type: 'text', required: false, advanced: true },
    { key: 'extra', label: 'Extra', type: 'text', required: false, showWhen: { field: 'mode', values: ['b'] } },
  ],
} as unknown as IntegrationProvider;
const SAVED = {
  id: 'c1', provider: 'fixture', type: 'google_forms', name: 'Mine', status: 'ACTIVE', config: { host: 'h', mode: 'a' },
} as unknown as Connection;

const setActiveTab = vi.fn();
let save: () => Promise<boolean>;
let reload: () => void;

function Page({ id }: { id?: string }) {
  const { config, form } = useConnectionForm(id, true, 'fixture');
  reload = () => config!.onReload!();
  save = async () => config!.onSave({ setActiveTab });
  return <Form {...form}>{config?.tabs[0].render({ editing: true } as never)}</Form>;
}

const refusal = (fieldErrors?: Record<string, string>) =>
  new ApiError('Refused.', 422, null, 'Refused.', null, fieldErrors && { fieldErrors });

async function refusedSave(fields?: Record<string, string>, id: string | undefined = 'c1') {
  service.update.mockRejectedValue(refusal(fields));
  service.create.mockRejectedValue(refusal(fields));
  render(<Page id={id} />);
  await waitFor(() => expect(screen.getByDisplayValue('h')).toBeInTheDocument());
  await act(async () => void (await save()));
}

beforeEach(() => {
  vi.clearAllMocks();
  service.providers.mockResolvedValue([PROVIDER]);
  service.get.mockResolvedValue(SAVED);
});

describe('a refused connection save', () => {
  it('stands beside its field, in focus, and no message covers the page', async () => {
    await refusedSave({ 'config.host': 'This host is private.' });
    const host = screen.getByDisplayValue('h');
    expect(host.closest('[data-slot=form-item]')).toHaveTextContent('This host is private.');
    expect(host).toHaveFocus();
    expect(setActiveTab).toHaveBeenCalledWith('configuration');
    expect(dismiss).toHaveBeenCalledWith('record-error');
    expect(error).not.toHaveBeenCalled();
  });

  it('stays while the value stays, and goes at the first change', async () => {
    await refusedSave({ 'config.host': 'This host is private.' });
    const host = screen.getByDisplayValue('h');
    await act(async () => fireEvent.blur(host));
    expect(screen.getByText('This host is private.')).toBeInTheDocument();
    await act(async () => fireEvent.change(host, { target: { value: 'h2' } }));
    expect(screen.queryByText('This host is private.')).not.toBeInTheDocument();
  });

  it('is gone once the record is loaded again', async () => {
    await refusedSave({ 'config.host': 'This host is private.' });
    service.get.mockResolvedValue({ ...SAVED });
    await act(async () => reload());
    await act(async () => fireEvent.blur(screen.getByDisplayValue('h')));
    expect(screen.queryByText('This host is private.')).not.toBeInTheDocument();
  });

  it('can be saved again with the same value (the reason may have gone)', async () => {
    await refusedSave({ 'config.host': 'This host is private.' });
    service.update.mockResolvedValue(SAVED);
    await act(async () => expect(await save()).toBe(true));
    expect(screen.queryByText('This host is private.')).not.toBeInTheDocument();
  });

  it('opens Advanced when the field is in there', async () => {
    await refusedSave({ 'config.pageSize': 'Too big.' });
    const row = screen.getByText('Too big.').closest('[data-slot=form-item]')!;
    expect(row.querySelector('input')).toHaveFocus();
  });

  it('takes the person to a dropdown too', async () => {
    await refusedSave({ 'config.mode': 'Pick another.' });
    expect(screen.getByText('Pick another.').closest('[data-slot=form-item]')!.querySelector('button')).toHaveFocus();
  });

  it('stands beside the provider when a second one is refused', async () => {
    await refusedSave({ provider: 'A Fixture connection already exists.' }, '');
    expect(screen.getByText('A Fixture connection already exists.')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Provider' })).toHaveFocus();
    expect(error).not.toHaveBeenCalled();
  });

  it('takes the person to an empty Name before the server is asked', async () => {
    render(<Page id="c1" />);
    const name = await screen.findByDisplayValue('Mine');
    await act(async () => fireEvent.change(name, { target: { value: '' } }));
    await act(async () => expect(await save()).toBe(false));
    expect(name).toHaveFocus();
    expect(name.closest('[data-slot=form-item]')!.querySelector('[data-slot=form-message]')).not.toBeEmptyDOMElement();
    expect(setActiveTab).toHaveBeenCalledWith('configuration');
    expect(service.update).not.toHaveBeenCalled();
  });

  it.each([
    ['names no field', undefined],
    ['names a field the form does not show', { 'config.extra': 'x' }],
    ['names an unknown field', { 'config.nope': 'x' }],
  ])('is still a message on top when it %s', async (_, fields) => {
    await refusedSave(fields as Record<string, string> | undefined);
    expect(error).toHaveBeenCalledWith('Refused.', { id: 'record-error' });
  });
});
