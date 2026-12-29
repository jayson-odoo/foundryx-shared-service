import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useForm } from 'react-hook-form';
import { Form } from '@/components/ui/form';
import { ConfigurationTab } from './connection-form-fields';
import { defaultsForProvider, type ConnectionFormValues } from './connection-schema';
import type { Connection, IntegrationProvider } from '@/types/integration';

// The shell's own dropdown; a bare provider-field `select` control is
// exercised directly here, no need for the real Radix Select internals.
vi.mock('@/components/platform/search-select', () => ({
  SearchSelect: ({
    value,
    onChange,
    ariaLabel,
    groups,
  }: {
    value: string | null;
    onChange: (v: string) => void;
    ariaLabel?: string;
    groups?: { label: string }[];
  }) => (
    <>
      <input aria-label={ariaLabel} value={value ?? ''} onChange={(e) => onChange(e.target.value)} />
      {groups?.map((g) => <span key={g.label}>{g.label}</span>)}
    </>
  ),
}));

/**
 * A fabricated provider with a `showWhen`-gated field (sprint-5/08, D11/
 * AC-08-04) - the generic mechanism is provider-agnostic, so this stands in
 * for the real `autocount` provider's `auth` select (S2 backend, not yet
 * wired) and proves the field COMPONENT half of the contract (the schema
 * half is `connection-schema.test.ts`).
 */
const PROVIDER: IntegrationProvider = {
  provider: 'fixture',
  type: 'erp',
  title: 'Fixture',
  description: '',
  icon: null,
  testLabel: 'Test',
  testTarget: null,
  fields: [
    {
      key: 'auth',
      label: 'Auth',
      type: 'select',
      required: true,
      defaultValue: 'basic',
      options: [
        { value: 'basic', label: 'Basic auth' },
        { value: 'none', label: 'No auth' },
      ],
    },
    { key: 'baseUrl', label: 'Base URL', type: 'text', required: true },
    {
      key: 'appId',
      label: 'AppId',
      type: 'text',
      required: true,
      showWhen: { field: 'auth', values: ['basic'] },
    },
    {
      key: 'password',
      label: 'Password',
      type: 'password',
      required: true,
      secret: true,
      showWhen: { field: 'auth', values: ['basic'] },
    },
  ],
};

function Wrapper({
  editing,
  defaultAuth = 'basic',
  provider = PROVIDER,
}: {
  editing: boolean;
  defaultAuth?: string;
  provider?: IntegrationProvider;
}) {
  const form = useForm<ConnectionFormValues>({
    defaultValues: { ...defaultsForProvider(PROVIDER), config: { auth: defaultAuth, baseUrl: '', appId: '' } },
  });
  return (
    <Form {...form}>
      <ConfigurationTab
        form={form}
        editing={editing}
        creating
        providers={[PROVIDER]}
        provider={provider}
        onProviderChange={vi.fn()}
        connection={null}
      />
    </Form>
  );
}

describe('ConfigurationTab - showWhen (sprint-5/08, D11/AC-08-04)', () => {
  it('shows the gated fields when the driver select is on their value', () => {
    render(<Wrapper editing defaultAuth="basic" />);
    expect(screen.getByText('AppId')).toBeInTheDocument();
    expect(screen.getByText('Password')).toBeInTheDocument();
  });

  it('hides the gated fields when the driver select is off their value', () => {
    render(<Wrapper editing defaultAuth="none" />);
    expect(screen.queryByText('AppId')).not.toBeInTheDocument();
    expect(screen.queryByText('Password')).not.toBeInTheDocument();
    // The always-shown field stays.
    expect(screen.getByText('Base URL')).toBeInTheDocument();
  });

  it('re-shows/hides reactively as the driver select changes', async () => {
    render(<Wrapper editing defaultAuth="basic" />);
    expect(screen.getByText('AppId')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('combobox'));
    fireEvent.click(await screen.findByText('No auth'));
    expect(screen.queryByText('AppId')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('combobox'));
    fireEvent.click(await screen.findByText('Basic auth', { selector: '[role="option"] *' }));
    expect(screen.getByText('AppId')).toBeInTheDocument();
  });

  it('a field with no showWhen is always shown, unaffected by any driver value', () => {
    render(<Wrapper editing defaultAuth="none" />);
    expect(screen.getByText('Base URL')).toBeInTheDocument();
  });
});

// SS-STOCK-PAGE-PAUSE-CONFIG - a provider's per-connection hint under a field.
const PAUSE_PROVIDER: IntegrationProvider = {
  ...PROVIDER,
  fields: [{ key: 'pagePauseSeconds', label: 'Pause between pages (seconds)', type: 'number', required: false, defaultValue: '0' }],
};

const PAUSE_CONNECTION: Connection = {
  id: 'c1',
  tenantId: 't1',
  provider: 'fixture',
  type: 'erp',
  name: 'REST',
  config: { pagePauseSeconds: '1' },
  status: 'ACTIVE',
  isActive: true,
  lastTestedAt: null,
  lastError: null,
  rateLimitPerMinute: 30,
  createdAt: '2026-11-27T00:00:00Z',
  updatedAt: '2026-11-27T00:00:00Z',
  fieldHints: {
    pagePauseSeconds: { kind: 'pageRun', pages: 70, lastRunSeconds: 129, lastPauseSeconds: 1, maxRunSeconds: 7200 },
  },
};

function PauseWrapper({ editing, connection }: { editing: boolean; connection: Connection }) {
  const form = useForm<ConnectionFormValues>({
    defaultValues: { ...defaultsForProvider(PAUSE_PROVIDER), config: { ...connection.config } },
  });
  return (
    <Form {...form}>
      <ConfigurationTab
        form={form}
        editing={editing}
        creating={false}
        providers={[PAUSE_PROVIDER]}
        provider={PAUSE_PROVIDER}
        onProviderChange={vi.fn()}
        connection={connection}
      />
    </Form>
  );
}

describe('ConfigurationTab - field hint (SS-STOCK-PAGE-PAUSE-CONFIG)', () => {
  it('shows the run estimate under the saved value', () => {
    render(<PauseWrapper editing={false} connection={PAUSE_CONNECTION} />);
    expect(screen.getByText('About 70 pages per run → about 2 min per run')).toBeInTheDocument();
  });

  it('recomputes the estimate while the pause is typed', () => {
    render(<PauseWrapper editing connection={PAUSE_CONNECTION} />);
    fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '60' } });
    expect(screen.getByText('About 70 pages per run → about 70 min per run')).toBeInTheDocument();
  });

  it('shows no hint before any run is known', () => {
    const { container } = render(
      <PauseWrapper editing connection={{ ...PAUSE_CONNECTION, fieldHints: {} }} />,
    );
    expect(container.querySelector('[data-field-hint]')).toBeNull();
  });
});

describe('ConfigurationTab - copyValues', () => {
  const ORIGIN = 'https://app.example.com';

  it.each([true, false])('shows the addresses to copy (editing: %s)', (editing) => {
    render(<Wrapper editing={editing} provider={{ ...PROVIDER, copyValues: [{ label: 'Origin', value: ORIGIN }] }} />);
    // Text that wraps, not a one-line box that cuts a long address on a phone.
    expect(screen.getByRole('textbox', { name: 'Origin' })).toHaveTextContent(ORIGIN);
    expect(screen.getByRole('button', { name: 'Copy Origin' })).toBeInTheDocument();
  });

  it('shows none for a provider that has none', () => {
    render(<Wrapper editing />);
    expect(screen.queryByRole('button', { name: /^Copy / })).not.toBeInTheDocument();
  });
});

describe('ConfigurationTab - a secret that was never saved', () => {
  const SECRET = { ...PAUSE_PROVIDER, fields: [{ key: 'token', label: 'Token', type: 'password' as const, required: true, secret: true }] };
  function View({ savedSecrets }: { savedSecrets?: string[] | null }) {
    const form = useForm<ConnectionFormValues>({ defaultValues: defaultsForProvider(SECRET) });
    return (
      <Form {...form}>
        <ConfigurationTab
          form={form}
          editing={false}
          creating={false}
          providers={[SECRET]}
          provider={SECRET}
          onProviderChange={vi.fn()}
          connection={{ ...PAUSE_CONNECTION, savedSecrets }}
        />
      </Form>
    );
  }

  it.each([
    [[], 0],
    [['token'], 1],
    [null, 1],
  ])('shows dots only for a saved one (%s)', (savedSecrets, dots) => {
    render(<View savedSecrets={savedSecrets} />);
    expect(screen.queryAllByText('••••••••')).toHaveLength(dots);
  });
});

describe('a textarea field', () => {
  const LIST: IntegrationProvider = {
    ...PROVIDER,
    fields: [{ key: 'hosts', label: 'Allowed servers', type: 'textarea', required: false, defaultValue: 'a\nb:1' }],
  };

  function Host({ editing }: { editing: boolean }) {
    const form = useForm<ConnectionFormValues>({ defaultValues: defaultsForProvider(LIST) });
    const saved = { type: 'erp', provider: 'fixture', name: 'x', config: { hosts: 'a\nb:1' } } as unknown as Connection;
    return (
      <Form {...form}>
        <ConfigurationTab
          form={form}
          editing={editing}
          creating={false}
          providers={[LIST]}
          provider={LIST}
          onProviderChange={vi.fn()}
          connection={saved}
        />
      </Form>
    );
  }

  it('keeps one line per entry, in edit and in read mode', () => {
    const { unmount } = render(<Host editing />);
    const box = document.querySelector('textarea');
    expect(box?.value).toBe('a\nb:1');
    unmount();
    render(<Host editing={false} />);
    expect(screen.getByText((_t, el) => el?.textContent === 'a\nb:1' && el.tagName === 'SPAN')).toHaveClass('whitespace-pre-line');
  });
});

describe('ConfigurationTab - the designer image connection type has a plain name', () => {
  const IMAGE: IntegrationProvider = {
    ...PROVIDER,
    provider: 'studio_image_registry',
    type: 'image_registry',
    title: 'Designer image',
    fields: [],
  };

  function Tab({ creating }: { creating: boolean }) {
    const form = useForm<ConnectionFormValues>({ defaultValues: defaultsForProvider(IMAGE) });
    return (
      <Form {...form}>
        <ConfigurationTab
          form={form}
          editing={creating}
          creating={creating}
          providers={[IMAGE]}
          provider={IMAGE}
          onProviderChange={vi.fn()}
          connection={
            creating
              ? null
              : ({ provider: IMAGE.provider, type: IMAGE.type, name: 'Robot', config: {} } as Connection)
          }
        />
      </Form>
    );
  }

  it.each([
    ['provider picker heading', true],
    ['line under the provider', false],
  ])('%s', (_name, creating) => {
    render(<Tab creating={creating} />);
    expect(screen.getByText('App image')).toBeInTheDocument();
    expect(screen.queryByText('image_registry')).not.toBeInTheDocument();
  });
});
