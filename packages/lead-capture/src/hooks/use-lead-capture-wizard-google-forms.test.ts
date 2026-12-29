import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { WizardContext, WizardSource } from '../types/lead-capture-wizard';
import type { WizardCalls } from '../wizard/wizard-calls';

const { pickGoogleForm, launchGoogleOAuth } = vi.hoisted(() => ({ pickGoogleForm: vi.fn(), launchGoogleOAuth: vi.fn() }));
vi.mock('../lib/google-picker', () => ({ pickGoogleForm }));
vi.mock('@/lib/google-oauth', () => ({ launchGoogleOAuth }));

import { LeadCaptureError } from '../lib/errors';
import { currentStep, visibleSteps } from '../lib/lead-capture-wizard';
import { useLeadCaptureWizard } from './use-lead-capture-wizard';

const SCOPES = ['openid', 'email', 'https://www.googleapis.com/auth/drive.file'];
const SOURCE: WizardSource = {
  id: 'src-9',
  platform: 'google_forms',
  name: 'Enquiry',
  status: 'LIVE',
  pageId: 'form-1',
  pageName: 'Enquiry',
  formsMode: 'pick',
  formIds: ['form-1'],
  needsMapping: [],
  fieldMap: {},
  lastLeadAt: null,
  createdAt: '2026-12-22T00:00:00Z',
};
const CONTEXT: WizardContext = {
  branding: { name: 'Acme', logoUrl: null },
  channels: [{ key: 'google_forms', label: 'Google Forms', setup: 'automatic' }],
  login: { available: true, simulated: true, appId: null, configId: null, graphVersion: 'v25.0', scopes: [] },
  googleLogin: { available: false, simulated: true, clientId: null, scopes: [] },
  googleFormsLogin: { available: true, simulated: false, clientId: 'client-1', scopes: SCOPES },
  channel: 'google_forms',
  stopAfter: null,
  returnOrigin: 'https://crm.example.com',
  source: null,
};
const PICKER = { accessToken: 'short-token', pickerApiKey: 'browser-key', projectNumber: '123', forms: [] };

const svc = {
  redeem: vi.fn(),
  context: vi.fn(),
  googleFormsLogin: vi.fn(),
  googleFormsPicker: vi.fn(),
  googleFormsConnect: vi.fn(),
  login: vi.fn(),
  connect: vi.fn(),
  forms: vi.fn(),
  saveForms: vi.fn(),
  fields: vi.fn(),
  questions: vi.fn(),
  finish: vi.fn(),
};
const opener = { postMessage: vi.fn(), closed: false };

async function open(context: Partial<WizardContext> = {}) {
  window.history.replaceState(null, '', '/public/lead-capture/connect#s=secret-value-0123456789abcdef');
  svc.context.mockResolvedValue({ ...CONTEXT, ...context });
  const { result } = renderHook(() => useLeadCaptureWizard(svc as unknown as WizardCalls));
  await waitFor(() => expect(result.current.phase).toBe('ready'));
  return result;
}

describe('useLeadCaptureWizard, Google Forms', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    svc.redeem.mockResolvedValue({ accessToken: 't', expiresAt: '2999-01-01T00:00:00Z', returnOrigin: null, sourceId: null });
    svc.googleFormsPicker.mockResolvedValue(PICKER);
    svc.googleFormsConnect.mockResolvedValue(SOURCE);
    svc.finish.mockResolvedValue({
      source: SOURCE,
      connectedBy: null,
      connectedAt: null,
      testLeadAt: null,
      testLeadFormName: null,
      waitingForRealLead: true,
    });
    launchGoogleOAuth.mockResolvedValue({ code: 'code-1', redirectUri: 'https://host/wa-callback' });
    pickGoogleForm.mockResolvedValue('form-1');
    Object.defineProperty(window, 'opener', { value: opener, configurable: true });
    vi.spyOn(window, 'close').mockImplementation(() => {});
  });
  afterEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    Object.defineProperty(window, 'opener', { value: null, configurable: true });
  });

  it('opens on the sign-in, then one picker, then done', async () => {
    const result = await open();
    expect(currentStep(result.current.state)).toBe('signin');
    await act(() => result.current.signIn());

    expect(launchGoogleOAuth).toHaveBeenCalledWith({ clientId: 'client-1', scopes: SCOPES, onlyTheseScopes: true });
    expect(svc.googleFormsLogin).toHaveBeenCalledWith('t', 'code-1', 'https://host/wa-callback');
    expect(pickGoogleForm).toHaveBeenCalledWith({
      accessToken: 'short-token',
      apiKey: 'browser-key',
      projectNumber: '123',
      formId: null,
    });
    expect(svc.googleFormsConnect).toHaveBeenCalledWith('t', 'form-1');
    await waitFor(() => expect(result.current.phase).toBe('done'));
    expect(svc.finish).toHaveBeenCalledOnce();
    expect(opener.postMessage).not.toHaveBeenCalled(); // the person reads the summary first
    act(() => result.current.close());
    expect(opener.postMessage).toHaveBeenCalledWith({ type: 'lead-capture:done', sourceId: 'src-9' }, 'https://crm.example.com');
  });

  it('keeps no token or key after the picker closed, in the page or its storage', async () => {
    pickGoogleForm.mockResolvedValue(null);
    const result = await open();
    await act(() => result.current.signIn());
    const kept = JSON.stringify(result.current) + JSON.stringify({ ...window.sessionStorage }) + document.body.innerHTML;
    expect(kept).not.toContain('short-token');
    expect(kept).not.toContain('browser-key');

    // Closed without a choice: the button asks the server again.
    expect(currentStep(result.current.state)).toBe('form');
    pickGoogleForm.mockResolvedValue('form-1');
    await act(() => result.current.chooseGoogleForm());
    expect(svc.googleFormsPicker).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(result.current.phase).toBe('done'));
  });

  it('names the reason Google refused the form and lets the person choose again', async () => {
    svc.googleFormsConnect.mockRejectedValueOnce(new LeadCaptureError('This form was deleted.', 400, 'google_refused'));
    const result = await open();
    await act(() => result.current.signIn());
    expect(result.current.problem).toEqual({ screen: 'form-refused', message: 'This form was deleted.' });
    expect(result.current.state.signedIn).toBe(true);
    await act(() => result.current.chooseGoogleForm());
    await waitFor(() => expect(result.current.phase).toBe('done'));
    expect(launchGoogleOAuth).toHaveBeenCalledOnce();
  });

  it('a reconnect shows only the form it was connected with', async () => {
    const result = await open({ channel: null, source: { ...SOURCE, status: 'NEEDS_RECONNECT' } });
    expect(currentStep(result.current.state)).toBe('signin');
    await act(() => result.current.signIn());
    expect(pickGoogleForm).toHaveBeenCalledWith(expect.objectContaining({ formId: 'form-1' }));
  });

  it('practice mode lists the sample forms here, with no Google window', async () => {
    svc.googleFormsPicker.mockResolvedValue({
      accessToken: null,
      pickerApiKey: null,
      projectNumber: null,
      forms: [{ id: 'form-1', name: 'Enquiry' }],
    });
    const result = await open({ googleFormsLogin: { ...CONTEXT.googleFormsLogin!, simulated: true, clientId: null } });
    await act(() => result.current.signIn());
    expect(launchGoogleOAuth).not.toHaveBeenCalled();
    expect(pickGoogleForm).not.toHaveBeenCalled();
    expect(result.current.sampleForms).toEqual([{ id: 'form-1', name: 'Enquiry' }]);
    await act(() => result.current.connectGoogleForm('form-1'));
    await waitFor(() => expect(result.current.phase).toBe('done'));
  });

  it('stopAfter "forms" tells the opener and closes without waiting', async () => {
    const result = await open({ stopAfter: 'forms' });
    await act(() => result.current.signIn());
    await waitFor(() => expect(window.close).toHaveBeenCalled());
    expect(opener.postMessage.mock.calls).toEqual([
      [{ type: 'lead-capture:done', sourceId: 'src-9' }, 'https://crm.example.com'],
    ]);
  });

  it('a finish that fails is not repeated: its button stays', async () => {
    svc.finish.mockRejectedValueOnce(new Error('Offline'));
    const result = await open();
    await act(() => result.current.signIn());
    await waitFor(() => expect(result.current.problem?.message).toBe('Offline'));
    expect(svc.finish).toHaveBeenCalledOnce();
    expect(currentStep(result.current.state)).toBeNull();
    await act(() => result.current.finish());
    expect(result.current.phase).toBe('done');
  });
});

describe('stopAfter "forms" on Facebook', () => {
  it('has no Fields or Test step and ends when the forms are saved', async () => {
    vi.resetAllMocks();
    const page = { ...SOURCE, id: 'src-fb', platform: 'facebook', status: 'WAITING_FOR_TEST' as const };
    svc.redeem.mockResolvedValue({ accessToken: 't', expiresAt: '2999-01-01T00:00:00Z', returnOrigin: null, sourceId: null });
    svc.login.mockResolvedValue([{ id: 'p', name: 'Page' }]);
    svc.connect.mockResolvedValue(page);
    svc.forms.mockResolvedValue({ formsMode: 'all', formIds: [], tosAccepted: true, data: [] });
    svc.saveForms.mockResolvedValue(page);
    svc.finish.mockResolvedValue({ source: page });
    const result = await open({ channel: 'facebook', stopAfter: 'forms' });
    await act(() => result.current.signIn());
    await act(() => result.current.connectPage());
    expect(visibleSteps(result.current.state).map((s) => s.key)).toEqual(['channel', 'signin', 'page', 'forms']);
    await act(() => result.current.saveForms());
    await waitFor(() => expect(result.current.phase).toBe('done'));
    expect(svc.questions).not.toHaveBeenCalled();
  });
});
