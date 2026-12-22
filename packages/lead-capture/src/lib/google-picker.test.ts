import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Callback = (result: { action?: string; docs?: { id: string }[] }) => void;

const seen: Record<string, unknown> = {};
let callback: Callback = () => {};
const dispose = vi.fn();
const setVisible = vi.fn();

class DocsView {
  constructor(view: string) {
    seen.view = view;
  }
  setMode(mode: string) {
    seen.mode = mode;
    return this;
  }
  setFileIds(ids: string) {
    seen.fileIds = ids;
    return this;
  }
}

class PickerBuilder {
  addView() {
    return this;
  }
  setOAuthToken(v: string) {
    seen.token = v;
    return this;
  }
  setDeveloperKey(v: string) {
    seen.key = v;
    return this;
  }
  setAppId(v: string) {
    seen.appId = v;
    return this;
  }
  setOrigin(v: string) {
    seen.origin = v;
    return this;
  }
  setTitle() {
    return this;
  }
  setCallback(fn: Callback) {
    callback = fn;
    return this;
  }
  build() {
    return { setVisible, dispose };
  }
}

const OPTIONS = { accessToken: 'short-token', apiKey: 'browser-key', projectNumber: '123' };
const host = window as unknown as Record<string, unknown>;

/** A fresh copy: the script is loaded once per page. */
const load = async () => (await import('./google-picker')).pickGoogleForm;

describe('pickGoogleForm', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.clearAllMocks();
    for (const key of Object.keys(seen)) delete seen[key];
    host.gapi = {
      load: (_name: string, options: { callback(): void }) => {
        host.google = {
          picker: {
            PickerBuilder,
            DocsView,
            ViewId: { FORMS: 'forms' },
            DocsViewMode: { LIST: 'list' },
            Action: { PICKED: 'picked', CANCEL: 'cancel', ERROR: 'error' },
          },
        };
        options.callback();
      },
    };
  });
  afterEach(() => {
    delete host.gapi;
    delete host.google;
    document.head.querySelectorAll('script').forEach((s) => s.remove());
  });

  it('lists Google Forms only, for this address, and answers the chosen one', async () => {
    const chosen = (await load())(OPTIONS);
    await vi.waitFor(() => expect(setVisible).toHaveBeenCalledWith(true));
    expect(seen).toEqual({
      view: 'forms',
      mode: 'list',
      token: 'short-token',
      key: 'browser-key',
      appId: '123',
      origin: window.location.origin,
    });
    callback({ action: 'loaded' });
    callback({ action: 'picked', docs: [{ id: 'form-1' }] });
    await expect(chosen).resolves.toBe('form-1');
    expect(dispose).toHaveBeenCalledOnce();
  });

  it('shows only the connected form on a reconnect; closing it chooses nothing', async () => {
    const chosen = (await load())({ ...OPTIONS, formId: 'form-1' });
    await vi.waitFor(() => expect(setVisible).toHaveBeenCalled());
    expect(seen.fileIds).toBe('form-1');
    callback({ action: 'cancel' });
    await expect(chosen).resolves.toBeNull();
  });

  it('says so in plain words when the picker or its script fails', async () => {
    const pick = await load();
    const failed = pick(OPTIONS);
    await vi.waitFor(() => expect(setVisible).toHaveBeenCalled());
    callback({ action: 'error' });
    await expect(failed).rejects.toThrow('Google could not open the list of forms. Try again.');

    delete host.gapi;
    vi.resetModules();
    const again = await load();
    const blocked = again(OPTIONS);
    const script = document.head.querySelector('script') as HTMLScriptElement;
    expect(script.src).toBe('https://apis.google.com/js/api.js');
    script.onerror?.(new Event('error'));
    await expect(blocked).rejects.toThrow('Google could not open the list of forms. Try again.');
  });
});
