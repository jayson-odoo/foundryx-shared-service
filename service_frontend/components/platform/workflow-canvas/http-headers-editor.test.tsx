import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { WorkflowKeyValue } from '@/types/workflows';
import { holdsReadableToken, secretHost } from '@/lib/secret-headers';
import type { WorkflowSecrets } from './builder-adapter';
import { HttpHeadersEditor } from './http-headers-editor';

const URL_ = 'https://api.example.com/v1';

function setup(rows: WorkflowKeyValue[], url = URL_, readable: { id: string; name: string }[] = []) {
  const onChange = vi.fn();
  const onError = vi.fn();
  const secrets: WorkflowSecrets = {
    create: vi.fn().mockResolvedValue({ secretId: 'sec_new', host: 'api.example.com' }),
    replace: vi.fn().mockResolvedValue({ secretId: 'sec_1', host: 'api.example.com' }),
    readableTokens: vi.fn().mockResolvedValue(readable),
  };
  render(
    <HttpHeadersEditor
      rows={rows}
      url={url}
      secrets={secrets}
      editing
      groups={[]}
      currentWorkflowId="wf_me"
      onChange={onChange}
      onError={onError}
    />,
  );
  return { onChange, onError, secrets };
}

const SAVED = { key: 'Authorization', value: '', secretId: 'sec_1', secretHost: 'api.example.com' };

describe('HttpHeadersEditor', () => {
  it('moves a typed token into a secret and drops the readable value', async () => {
    const { onChange, secrets } = setup([{ key: 'Authorization', value: 'Bearer abc' }]);
    expect(screen.getByText(/can read this value/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Make header 1 secret' }));
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith([
        { key: 'Authorization', value: '', secretId: 'sec_new', secretHost: 'api.example.com' },
      ]),
    );
    expect(secrets.create).toHaveBeenCalledWith({ value: 'Bearer abc', host: 'api.example.com' });
  });

  it('never shows a saved secret, and replaces it under the same reference', async () => {
    const { secrets } = setup([SAVED]);
    expect(screen.getByText('Secret saved')).toBeInTheDocument();
    expect(screen.queryByLabelText('Value 1')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Replace' }));
    fireEvent.change(screen.getByLabelText('Secret 1'), { target: { value: 'next' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save value' }));
    await waitFor(() =>
      expect(secrets.replace).toHaveBeenCalledWith('sec_1', { value: 'next', host: 'api.example.com' }),
    );
  });

  it('asks for the secret again when the host changes, as a new reference', async () => {
    const { secrets } = setup([SAVED], 'https://other.example.net/v1');
    expect(screen.getByText(/Enter it again for other.example.net/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Secret 1'), { target: { value: 'next' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save value' }));
    await waitFor(() =>
      expect(secrets.create).toHaveBeenCalledWith({ value: 'next', host: 'other.example.net' }),
    );
    expect(secrets.replace).not.toHaveBeenCalled();
  });

  it('needs a URL with a host before a secret is saved', () => {
    const { onError, secrets } = setup([{ key: 'Authorization', value: 'x' }], '{{ trigger.input.url }}');
    fireEvent.click(screen.getByRole('button', { name: 'Make header 1 secret' }));
    expect(onError).toHaveBeenCalledWith('Enter the URL first.');
    expect(secrets.create).not.toHaveBeenCalled();
  });

  it('names the other automations that still hold a readable token', async () => {
    setup([], URL_, [
      { id: 'wf_me', name: 'This one' },
      { id: 'wf_2', name: 'Old sync' },
    ]);
    expect(await screen.findByText('Old sync')).toBeInTheDocument();
    expect(screen.queryByText('This one')).toBeNull();
  });
});

describe('secret header helpers', () => {
  it('reads the host only from a literal https URL', () => {
    expect(secretHost('https://User@API.Example.com:8443/x?y=1')).toBe('api.example.com');
    expect(secretHost('https://api.example.com/{{ trigger.input.id }}')).toBe('api.example.com');
    expect(secretHost('https://{{ trigger.input.host }}/x')).toBeNull();
    expect(secretHost('http://api.example.com')).toBeNull();
  });

  it('finds a readable token in a definition', () => {
    const doc = (row: WorkflowKeyValue) => ({
      schemaVersion: 1,
      edges: [],
      nodes: [{ id: 'n', kind: 'action' as const, type: 'http.request', position: { x: 0, y: 0 }, config: { headers: [row] } }],
    });
    expect(holdsReadableToken(doc({ key: 'x-api-key', value: 'abc' }))).toBe(true);
    expect(holdsReadableToken(doc(SAVED))).toBe(false);
    expect(holdsReadableToken(doc({ key: 'Authorization', value: '{{ a }}' }))).toBe(false);
    expect(holdsReadableToken(doc({ key: 'X-Note', value: 'abc' }))).toBe(false);
  });
});
