/**
 * Google's own file picker, for choosing ONE Google Form. The app may read
 * only the form chosen here (scope `drive.file`), so the choice has to be made
 * in Google's window. The token and the key are passed in, used and forgotten.
 */
const SCRIPT_URL = 'https://apis.google.com/js/api.js';
const UNAVAILABLE = 'Google could not open the list of forms. Try again.';

interface PickerResult {
  action?: string;
  docs?: Array<{ id?: string; name?: string }>;
}

interface DocsView {
  setMode(mode: string): DocsView;
  setFileIds(ids: string): DocsView;
}

interface Picker {
  setVisible(visible: boolean): void;
  dispose(): void;
}

interface PickerBuilder {
  addView(view: DocsView): PickerBuilder;
  setOAuthToken(token: string): PickerBuilder;
  setDeveloperKey(key: string): PickerBuilder;
  setAppId(id: string): PickerBuilder;
  setOrigin(origin: string): PickerBuilder;
  setTitle(title: string): PickerBuilder;
  setCallback(callback: (result: PickerResult) => void): PickerBuilder;
  build(): Picker;
}

/** The parts of Google's script used here. */
interface PickerApi {
  PickerBuilder: new () => PickerBuilder;
  DocsView: new (viewId: string) => DocsView;
  ViewId: { FORMS: string };
  DocsViewMode: { LIST: string };
  Action: { PICKED: string; CANCEL: string; ERROR: string };
}

interface GoogleWindow {
  gapi?: { load(name: string, options: { callback(): void; onerror(): void }): void };
  google?: { picker?: PickerApi };
}

const googleWindow = () => window as unknown as GoogleWindow;

let loading: Promise<PickerApi> | null = null;

function loadScript(): Promise<void> {
  if (googleWindow().gapi) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = SCRIPT_URL;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => {
      script.remove();
      reject(new Error(UNAVAILABLE));
    };
    document.head.appendChild(script);
  });
}

function loadPicker(): Promise<PickerApi> {
  loading ??= loadScript()
    .then(
      () =>
        new Promise<PickerApi>((resolve, reject) => {
          const fail = () => reject(new Error(UNAVAILABLE));
          const { gapi } = googleWindow();
          if (!gapi) return fail();
          gapi.load('picker', {
            callback: () => {
              const api = googleWindow().google?.picker;
              if (api) resolve(api);
              else fail();
            },
            onerror: fail,
          });
        }),
    )
    .catch((error: unknown) => {
      loading = null; // the next try loads it again
      throw error;
    });
  return loading;
}

export interface PickFormOptions {
  accessToken: string;
  apiKey: string;
  projectNumber: string;
  /** Reconnect: show only this form. */
  formId?: string | null;
}

/** Opens the picker. The chosen form's id, or null when the person closed it. */
export async function pickGoogleForm(options: PickFormOptions): Promise<string | null> {
  const api = await loadPicker();
  return new Promise((resolve, reject) => {
    const view = new api.DocsView(api.ViewId.FORMS).setMode(api.DocsViewMode.LIST);
    if (options.formId) view.setFileIds(options.formId);
    const picker = new api.PickerBuilder()
      .addView(view)
      .setOAuthToken(options.accessToken)
      .setDeveloperKey(options.apiKey)
      .setAppId(options.projectNumber)
      .setOrigin(window.location.origin)
      .setTitle('Choose a Google Form')
      .setCallback((result) => {
        if (result.action === api.Action.PICKED) {
          picker.dispose();
          resolve(result.docs?.[0]?.id ?? null);
        } else if (result.action === api.Action.CANCEL) {
          picker.dispose();
          resolve(null);
        } else if (result.action === api.Action.ERROR) {
          picker.dispose();
          reject(new Error(UNAVAILABLE));
        }
      })
      .build();
    picker.setVisible(true);
  });
}
