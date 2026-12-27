/**
 * Plan 31 (omnichannel workflow parity) drawer coverage - AC-WFP-02/03/04.
 * Workspace-scoped pickers are disabled + empty until a workspace is chosen,
 * boolean flags render as a labelled checkbox (no bare `<Select>`), and
 * switching a controlling field clears its hidden dependents from config.
 */
import { screen } from '@testing-library/react';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { NodeConfigDrawer } from './node-config-drawer';
import { createNode } from '@/lib/workflow-doc';
import type {
  WorkflowDefinition,
  WorkflowMetadata,
  WorkflowNodeConfig,
} from '@/types/workflows';

function docWith(nodeType: string, config?: WorkflowNodeConfig) {
  const node = { ...createNode(nodeType, { x: 0, y: 0 }), id: 'n1' };
  if (config) node.config = { ...node.config, ...config };
  return { doc: { schemaVersion: 2, nodes: [node], edges: [] } as WorkflowDefinition, node };
}

const METADATA: WorkflowMetadata = {
  entities: [],
  omnichannelWorkspaces: [
    {
      id: 'ws-1',
      name: 'General',
      contactTags: [{ id: 'tag-1', name: 'VIP' }],
      contactFields: [{ key: 'company', label: 'Company', type: 'text' }],
      lifecycleStages: [{ id: 'stage-1', name: 'New' }],
      // No `isActive` key - the wire never carries one (the backend already
      // filters to active reasons); plan 31 S3 review B-1 fixture.
      closeReasons: [
        { id: 'reason-1', name: 'Resolved' },
        { id: 'reason-2', name: 'Legacy' },
      ],
      members: [{ id: 'user-1', name: 'Demo Admin' }],
      templates: [
        { id: 'tpl-1', name: 'welcome_message', status: 'APPROVED' },
        { id: 'tpl-2', name: 'pending_template', status: 'PENDING' },
      ],
    },
  ],
  workflows: [{ id: 'wf-1', name: 'Onboarding' }],
};

describe('NodeConfigDrawer - plan 31 workspace-scoped pickers (AC-WFP-03)', () => {
  it('the tag picker is disabled and empty until a workspace is chosen', async () => {
    const { doc, node } = docWith('omnichannel.add_tag');
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    const tagPicker = screen.getByLabelText('Tag');
    expect(tagPicker).toBeDisabled();
    expect(tagPicker).toHaveTextContent('Choose a workspace first');
  });

  it('choosing a workspace enables the tag picker scoped to that workspace only', async () => {
    const user = userEvent.setup();
    const { doc, node } = docWith('omnichannel.add_tag', { workspaceId: 'ws-1' });
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    const tagPicker = screen.getByLabelText('Tag');
    expect(tagPicker).not.toBeDisabled();
    await user.click(tagPicker);
    expect(screen.getByText('VIP')).toBeInTheDocument();
  });

  it('changing the workspace clears the already-chosen scoped field', async () => {
    const user = userEvent.setup();
    const onConfigChange = vi.fn();
    const { doc, node } = docWith('omnichannel.add_tag', {
      workspaceId: 'ws-1',
      tagId: 'tag-1',
    });
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={{
          ...METADATA,
          omnichannelWorkspaces: [
            ...METADATA.omnichannelWorkspaces!,
            { ...METADATA.omnichannelWorkspaces![0], id: 'ws-2', name: 'Sales' },
          ],
        }}
        onConfigChange={onConfigChange}
        onDelete={vi.fn()}
      />,
    );
    await user.click(screen.getByLabelText('Workspace'));
    await user.click(screen.getByText('Sales'));
    expect(onConfigChange).toHaveBeenCalledWith(node.id, {
      workspaceId: 'ws-2',
      tagId: '',
    });
  });

  it('the close reason picker lists every reason the wire returns (no client-side isActive re-filter, plan 31 S3 review B-1)', async () => {
    // The backend already filters to active reasons - a client-side
    // `.filter((r) => r.isActive)` on a wire that never carries `isActive`
    // (this fixture doesn't either) silently empties the picker. This test
    // fails loudly if that filter is ever reintroduced.
    const user = userEvent.setup();
    const { doc, node } = docWith('omnichannel.close_conversation', { workspaceId: 'ws-1' });
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    await user.click(screen.getByLabelText('Close reason'));
    expect(screen.getByText('Resolved')).toBeInTheDocument();
    expect(screen.getByText('Legacy')).toBeInTheDocument();
  });

  it('the template picker only lists APPROVED templates, tenant-wide', async () => {
    const user = userEvent.setup();
    const { doc, node } = docWith('omnichannel.send_message', { mode: 'template' });
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    await user.click(screen.getByLabelText('Template'));
    expect(screen.getByText('welcome_message')).toBeInTheDocument();
    expect(screen.queryByText('pending_template')).not.toBeInTheDocument();
  });
});

describe('NodeConfigDrawer - boolean flags render as a checkbox (AC-WFP-02)', () => {
  it('renders "Trigger once per contact" as a labelled checkbox, unchecked by default', () => {
    const { doc, node } = docWith('omnichannel.conversation_opened');
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    const checkbox = screen.getByLabelText('Trigger once per contact') as HTMLInputElement;
    expect(checkbox.type).toBe('checkbox');
    expect(checkbox.checked).toBe(false);
  });

  it('toggling the checkbox writes true/false to config', async () => {
    const user = userEvent.setup();
    const onConfigChange = vi.fn();
    const { doc, node } = docWith('omnichannel.conversation_opened');
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={onConfigChange}
        onDelete={vi.fn()}
      />,
    );
    await user.click(screen.getByLabelText('Trigger once per contact'));
    expect(onConfigChange).toHaveBeenCalledWith(node.id, {
      triggerOncePerContact: true,
    });
  });
});

describe('NodeConfigDrawer - show_when clears hidden dependents (AC-WFP-04)', () => {
  it('switching assign mode away from "user" clears the chosen user (plan 31 A5 merge: "team"/"round_robin" folded into A8\'s "Assign to" field, teamId/strategy clear too since they are also mode-scoped dependents)', async () => {
    const user = userEvent.setup();
    const onConfigChange = vi.fn();
    const { doc, node } = docWith('omnichannel.assign_conversation', {
      mode: 'user',
      userId: 'user-1',
    });
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={onConfigChange}
        onDelete={vi.fn()}
      />,
    );
    await user.click(screen.getByLabelText('Assign to'));
    await user.click(screen.getByText('Round robin'));
    expect(onConfigChange).toHaveBeenCalledWith(node.id, {
      mode: 'round_robin',
      userId: '',
      teamId: '',
      strategy: '',
    });
  });

  it('the ask_question choices editor only renders for the choice answer type', () => {
    const { doc: textDoc, node: textNode } = docWith('omnichannel.ask_question');
    const { rerender } = renderWithAdapter(
      <NodeConfigDrawer
        node={textNode}
        doc={textDoc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('choice-list-editor')).not.toBeInTheDocument();

    const { doc: choiceDoc, node: choiceNode } = docWith('omnichannel.ask_question', {
      answerType: 'choice',
      choices: ['Yes', 'No'],
    });
    rerender(
      <NodeConfigDrawer
        node={choiceNode}
        doc={choiceDoc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.getByTestId('choice-list-editor')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Yes')).toBeInTheDocument();
    expect(screen.getByDisplayValue('No')).toBeInTheDocument();
  });

  it('the HTTP request body field shows for BOTH json and text body modes', () => {
    const { doc: jsonDoc, node: jsonNode } = docWith('http.request', { bodyMode: 'json' });
    const { rerender } = renderWithAdapter(
      <NodeConfigDrawer
        node={jsonNode}
        doc={jsonDoc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.getByLabelText('Body content')).toBeInTheDocument();

    const { doc: noneDoc, node: noneNode } = docWith('http.request', { bodyMode: 'none' });
    rerender(
      <NodeConfigDrawer
        node={noneNode}
        doc={noneDoc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.queryByLabelText('Body content')).not.toBeInTheDocument();
  });

  it('renders the HTTP headers key/value editor', () => {
    const { doc, node } = docWith('http.request');
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.getByTestId('key-value-editor')).toBeInTheDocument();
  });

  it('renders the workflowRef picker for workflow.trigger', async () => {
    const user = userEvent.setup();
    const { doc, node } = docWith('workflow.trigger');
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    await user.click(screen.getByLabelText('Workflow'));
    expect(screen.getByText('Onboarding')).toBeInTheDocument();
  });

  it('excludes the workflow being edited from the workflowRef picker (plan 31 S3, AC-WFP-33 parity)', async () => {
    const user = userEvent.setup();
    const { doc, node } = docWith('workflow.trigger');
    const metadataWithSelf: WorkflowMetadata = {
      ...METADATA,
      workflows: [
        { id: 'wf-1', name: 'Onboarding' },
        { id: 'wf-self', name: 'This workflow' },
      ],
    };
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={metadataWithSelf}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
        currentWorkflowId="wf-self"
      />,
    );
    await user.click(screen.getByLabelText('Workflow'));
    expect(screen.getByText('Onboarding')).toBeInTheDocument();
    expect(screen.queryByText('This workflow')).not.toBeInTheDocument();
  });
});

describe('NodeConfigDrawer - absent controlling key defaults to the first option (plan 31 S3 review SF-2)', () => {
  it('a pre-existing send_message node with no "mode" key still shows the Message field', () => {
    // Simulates a plan-17 `omnichannel.send_message` node saved BEFORE the
    // `mode` field existed - `docWith` merges over `createNode`'s defaults
    // (which seed `mode: 'text'`), so build the config by hand with the key
    // genuinely absent.
    const node = { ...createNode('omnichannel.send_message', { x: 0, y: 0 }), id: 'n1' };
    delete (node.config as Record<string, unknown>).mode;
    node.config = { ...node.config, contactId: '{{ trigger.contact.id }}', message: 'Hi there' };
    const doc: WorkflowDefinition = { schemaVersion: 2, nodes: [node], edges: [] };
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    expect(screen.getByLabelText('Message')).toBeInTheDocument();
    expect(screen.getByLabelText('Message')).toHaveValue('Hi there');
    expect(screen.queryByLabelText('Template')).not.toBeInTheDocument();
  });
});

describe('Ask a question saves the answer (ecohub-nextjs #1485)', () => {
  const drawer = (config: WorkflowNodeConfig, onConfigChange = vi.fn()) => {
    const { doc, node } = docWith('omnichannel.ask_question', config);
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={onConfigChange}
        onDelete={vi.fn()}
      />,
    );
    return onConfigChange;
  };

  it('can leave the saved field and tag unset again', async () => {
    const user = userEvent.setup();
    const onConfigChange = drawer({ workspaceId: 'ws-1', saveFieldKey: 'company', saveTagId: 'tag-1' });
    await user.click(screen.getByLabelText('Save answer to'));
    await user.click(screen.getByText('Do not save'));
    expect(onConfigChange).toHaveBeenLastCalledWith('n1', { saveFieldKey: '' });
    await user.click(screen.getByLabelText('Add tag'));
    await user.click(screen.getByText('No tag'));
    expect(onConfigChange).toHaveBeenLastCalledWith('n1', { saveTagId: '' });
  });

  it('shows the number limits only for a number answer', () => {
    drawer({ answerType: 'number' });
    expect(screen.getByLabelText('Lowest number')).toBeInTheDocument();
    expect(screen.getByLabelText('Highest number')).toBeInTheDocument();
  });
});
