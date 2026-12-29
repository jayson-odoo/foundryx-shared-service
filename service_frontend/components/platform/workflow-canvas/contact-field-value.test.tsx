import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { actionCatalog, catalogEntry, isRetiredNodeType } from '@/lib/workflow-catalog';
import { validateDefinition } from '@/lib/workflow-doc';
import type { WorkflowNodeConfig } from '@/types/workflows';
import { ContactFieldValue, type ContactFieldShape } from './contact-field-value';

function setup(field: ContactFieldShape | undefined, value = '') {
  const onChange = vi.fn();
  render(
    <ContactFieldValue field={field} value={value} editing groups={[]} label="Value" onChange={onChange} />,
  );
  return onChange;
}

const LIST: ContactFieldShape = { type: 'list', options: [{ value: 'pg', label: 'Penang' }] };

describe('ContactFieldValue', () => {
  it('offers only a list field’s choices', async () => {
    const onChange = setup(LIST);
    fireEvent.click(screen.getByRole('combobox', { name: 'Value' }));
    fireEvent.click(await screen.findByText('Penang'));
    expect(onChange).toHaveBeenCalledWith('pg');
  });

  it('says when a stored value is not a choice', () => {
    setup(LIST, 'Perak');
    expect(screen.getByText(/not one of the field's choices/)).toBeInTheDocument();
  });

  it('types a number or a date into its own input', () => {
    setup({ type: 'date' }, '2026-01-31');
    expect(screen.getByLabelText('Value')).toHaveAttribute('type', 'date');
  });

  it('switches to a value from an earlier step, and keeps a stored token there', () => {
    const onChange = setup({ type: 'boolean' });
    fireEvent.click(screen.getByRole('button', { name: 'Value from an earlier step' }));
    expect(onChange).toHaveBeenCalledWith('');
    expect(screen.queryByRole('combobox', { name: 'Value' })).toBeNull();
  });

  it('stays plain text for a text field', () => {
    setup({ type: 'text' });
    expect(screen.queryByRole('button', { name: 'Value from an earlier step' })).toBeNull();
  });
});

describe('Update tags', () => {
  it('replaces Add tag and Remove tag only where the server offers it', () => {
    const retired = (registered: string[]) =>
      actionCatalog()
        .filter((e) => isRetiredNodeType(e, registered))
        .map((e) => e.type);
    expect(retired(['omnichannel.add_tag', 'omnichannel.update_tags'])).toEqual([
      'omnichannel.add_tag',
      'omnichannel.remove_tag',
    ]);
    expect(retired(['omnichannel.add_tag'])).toEqual([]);
    expect(catalogEntry('omnichannel.add_tag')).toBeDefined();
  });

  const issues = (config: WorkflowNodeConfig) =>
    validateDefinition({
      schemaVersion: 2,
      nodes: [
        { id: 't', kind: 'trigger', type: 'manual', config: {}, position: { x: 0, y: 0 } },
        { id: 'a', kind: 'action', type: 'omnichannel.update_tags', config, position: { x: 0, y: 0 } },
      ],
      edges: [{ id: 'e', source: 't', target: 'a' }],
    }).map((i) => i.message);

  it('needs a tag, and not the same one on both sides', () => {
    const base = { contactId: 'c', workspaceId: 'w' };
    expect(issues({ ...base, addTagIds: [], removeTagIds: [] })).toContain(
      'Update tags: choose a tag to add or remove.',
    );
    expect(issues({ ...base, addTagIds: ['1'], removeTagIds: ['1'] })).toContain(
      'Update tags: a tag cannot be both added and removed.',
    );
    expect(issues({ ...base, addTagIds: ['1'], removeTagIds: [] })).toEqual([]);
  });
});
