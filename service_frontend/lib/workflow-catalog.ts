/**
 * Frontend node catalog (plan sprint-2/08 D8, fanned out in sprint-2/09 D7/D8)
 * - mirror of the backend `app/workflow_engine/registry.py` TriggerDef/
 * ActionDef. Drives the palette, the config drawer (field schema), and the
 * dynamic-content picker (output schema). The entity triggers expose dynamic
 * `trigger.record.*` outputs resolved from the chosen entity's metadata (the
 * drawer injects them - the catalog lists only the static seed).
 */
import type {
  ActionCatalogEntry,
  IfCatalogEntry,
  NodeCatalogEntry,
  TriggerCatalogEntry,
} from '@/types/workflows';

/** Output seed shared by every entity trigger (record id + actor + action).
 * The chosen entity's fields are appended as `trigger.record.<field>` live. */
const ENTITY_TRIGGER_OUTPUTS = [
  { key: 'trigger.record.id', label: 'Record · id' },
  { key: 'trigger.action', label: 'Action' },
  { key: 'trigger.actor.name', label: 'Actor name' },
  { key: 'trigger.actor.email', label: 'Actor email' },
];

/** Output seed shared by every omnichannel contact-scoped trigger (plan 31
 * §5.2) - the contact, the conversation and the workspace it happened in. */
const OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS = [
  { key: 'trigger.contact.id', label: 'Contact · id' },
  { key: 'trigger.contact.name', label: 'Contact · name' },
  { key: 'trigger.contact.phone', label: 'Contact · phone' },
  { key: 'trigger.conversationId', label: 'Conversation id' },
  { key: 'trigger.workspaceId', label: 'Workspace id' },
  { key: 'trigger.actor.name', label: 'Actor name' },
  { key: 'trigger.actor.email', label: 'Actor email' },
];

/** The "trigger once per contact" flag every plan-31 contact trigger offers
 * (D-A5-4) - a labelled checkbox, not a `select`, matching the existing
 * boolean-flag convention (OutputParamsEditor's Required/Stateful rows). */
const TRIGGER_ONCE_PER_CONTACT_FIELD = {
  key: 'triggerOncePerContact',
  label: 'Trigger once per contact',
  type: 'boolean' as const,
};

export const TRIGGER_CATALOG: TriggerCatalogEntry[] = [
  {
    kind: 'trigger',
    type: 'manual',
    label: 'Manual',
    description: 'Run on demand from a button (with optional inputs).',
    icon: 'MousePointerClick',
    category: 'Triggers',
    fields: [
      {
        key: 'inputs',
        label: 'Run inputs',
        type: 'inputs',
      },
    ],
    // Manual inputs append `trigger.input.<key>` dynamically (resolved by the
    // picker from the node config); the static seed is the run metadata.
    outputs: [
      { key: 'trigger.triggeredBy', label: 'Triggered by' },
      { key: 'trigger.actor.name', label: 'Actor name' },
      { key: 'trigger.actor.email', label: 'Actor email' },
    ],
  },
  {
    kind: 'trigger',
    type: 'entity.created',
    label: 'Record created',
    description: 'Fires when a record of the chosen entity is created.',
    icon: 'FilePlus2',
    category: 'Triggers',
    fields: [{ key: 'entityType', label: 'Entity', type: 'entity', required: true }],
    outputs: ENTITY_TRIGGER_OUTPUTS,
  },
  {
    kind: 'trigger',
    type: 'entity.updated',
    label: 'Record updated',
    description: 'Fires when a record of the chosen entity is updated.',
    icon: 'FilePenLine',
    category: 'Triggers',
    fields: [{ key: 'entityType', label: 'Entity', type: 'entity', required: true }],
    outputs: [...ENTITY_TRIGGER_OUTPUTS, { key: 'trigger.changedFields', label: 'Changed fields' }],
  },
  {
    kind: 'trigger',
    type: 'entity.deleted',
    label: 'Record deleted',
    description: 'Fires when a record of the chosen entity is deleted.',
    icon: 'FileX',
    category: 'Triggers',
    fields: [{ key: 'entityType', label: 'Entity', type: 'entity', required: true }],
    outputs: ENTITY_TRIGGER_OUTPUTS,
  },
  {
    kind: 'trigger',
    type: 'entity.field_changed',
    label: 'Field changed',
    description: 'Fires when a specific field on the chosen entity changes.',
    icon: 'PencilLine',
    category: 'Triggers',
    fields: [
      { key: 'entityType', label: 'Entity', type: 'entity', required: true },
      { key: 'field', label: 'Field', type: 'field', required: true },
    ],
    outputs: [...ENTITY_TRIGGER_OUTPUTS, { key: 'trigger.changedFields', label: 'Changed fields' }],
  },
  {
    kind: 'trigger',
    type: 'entity.status_changed',
    label: 'Status changed',
    description: 'Fires when the chosen entity moves between statuses.',
    icon: 'Activity',
    category: 'Triggers',
    fields: [
      { key: 'entityType', label: 'Entity', type: 'entity', required: true, entityFilter: 'status' },
      { key: 'fromStatus', label: 'From status', type: 'status' },
      { key: 'toStatus', label: 'To status', type: 'status' },
    ],
    outputs: [
      { key: 'trigger.record.id', label: 'Record · id' },
      { key: 'trigger.fromStatus', label: 'From status' },
      { key: 'trigger.toStatus', label: 'To status' },
      { key: 'trigger.actor.name', label: 'Actor name' },
    ],
  },
  {
    kind: 'trigger',
    type: 'entity.shortcut',
    label: 'Shortcut',
    description: 'Fires when an agent runs this workflow as a shortcut on a record.',
    icon: 'Zap',
    category: 'Triggers',
    fields: [
      { key: 'entityType', label: 'Entity', type: 'entity', required: true, entityFilter: 'shortcut' },
    ],
    outputs: ENTITY_TRIGGER_OUTPUTS,
  },
  {
    kind: 'trigger',
    type: 'schedule.cron',
    label: 'Schedule',
    description: 'Runs on a recurring schedule in a chosen timezone.',
    icon: 'CalendarClock',
    category: 'Triggers',
    fields: [{ key: 'cron', label: 'Runs', type: 'cron', required: true }],
    outputs: [{ key: 'trigger.firedAt', label: 'Fired at', type: 'date' }],
  },
  {
    kind: 'trigger',
    type: 'form.submitted',
    label: 'Form submitted',
    description: 'Fires when a chosen form receives a submission.',
    icon: 'ClipboardCheck',
    category: 'Triggers',
    fields: [{ key: 'formId', label: 'Form', type: 'form', required: true }],
    // `trigger.answers.<key>` outputs are dynamic per selected form (resolved by
    // the picker from the workflow metadata); the static seed is the run meta.
    outputs: [
      { key: 'trigger.formId', label: 'Form id' },
      { key: 'trigger.submissionId', label: 'Submission id' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.automation_started',
    label: 'Started by another automation',
    description: 'Runs when another automation starts it for a contact.',
    icon: 'Workflow',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'inputs', label: 'Values it receives', type: 'inputs' },
    ],
    outputs: [
      { key: 'trigger.contact.id', label: 'Contact · id' },
      { key: 'trigger.contact.name', label: 'Contact · name' },
      { key: 'trigger.contact.phone', label: 'Contact · phone' },
      { key: 'trigger.conversationId', label: 'Conversation id' },
      { key: 'trigger.workspaceId', label: 'Workspace id' },
      { key: 'trigger.parentRunId', label: 'Started by run id' },
      { key: 'trigger.parentWorkflowName', label: 'Started by automation' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.message_received',
    label: 'Incoming omnichannel message',
    description: 'Fires when a message arrives on WhatsApp, Messenger, Instagram or web chat (a chosen channel, or any).',
    icon: 'MessageCircle',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'channelId', label: 'Channel', type: 'omnichannelChannel' },
      // Plan 32 / A7a S6 (AC-CHN-58) - independent of the specific-channel
      // field above; unset = any type. `omnichannelChannelType` renders as a
      // SearchSelect with an explicit "All types" option (foolproof-UI).
      { key: 'channelType', label: 'Channel type', type: 'omnichannelChannelType' },
    ],
    outputs: [
      { key: 'trigger.message.id', label: 'Message · id' },
      { key: 'trigger.message.text', label: 'Message · text' },
      { key: 'trigger.message.type', label: 'Message · type' },
      { key: 'trigger.message.mediaUrl', label: 'Message · media URL' },
      { key: 'trigger.contact.id', label: 'Contact · id' },
      { key: 'trigger.contact.name', label: 'Contact · name' },
      { key: 'trigger.contact.phone', label: 'Contact · phone' },
      { key: 'trigger.channel.id', label: 'Channel · id' },
      { key: 'trigger.channel.name', label: 'Channel · name' },
      { key: 'trigger.channelType', label: 'Channel · type' },
      { key: 'trigger.conversationId', label: 'Conversation id' },
    ],
  },
  // ---- plan 31 (omnichannel workflow parity) - conversation/contact triggers ----
  {
    kind: 'trigger',
    type: 'omnichannel.conversation_opened',
    label: 'Conversation opened',
    description: 'Fires when a conversation moves to open (first contact or a reopen).',
    icon: 'FolderOpen',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'channelId', label: 'Channel', type: 'omnichannelChannel' },
      { key: 'reopenOnly', label: 'Only on reopen', type: 'boolean' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.isReopen', label: 'Is reopen', type: 'boolean' },
      { key: 'trigger.channelId', label: 'Channel id' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.conversation_closed',
    label: 'Conversation closed',
    description: 'Fires when a conversation is closed, optionally for one close reason.',
    icon: 'FolderX',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'closeReasonId', label: 'Close reason', type: 'omnichannelCloseReason' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.closeReasonId', label: 'Close reason id' },
      { key: 'trigger.closeReasonLabel', label: 'Close reason' },
      { key: 'trigger.note', label: 'Note' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.conversation_assigned',
    label: 'Conversation assigned',
    description: 'Fires when a conversation is assigned, reassigned, or unassigned.',
    icon: 'UserCheck',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'assigneeUserId', label: 'Assignee', type: 'omnichannelMember' },
      { key: 'onUnassign', label: 'Only on unassign', type: 'boolean' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.assigneeUserId', label: 'Assignee id' },
      { key: 'trigger.previousAssigneeUserId', label: 'Previous assignee id' },
      { key: 'trigger.assignedVia', label: 'Assigned via' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.contact_tag_added',
    label: 'Contact tag added',
    description: 'Fires when a tag is added to a contact, optionally for one tag.',
    icon: 'Tag',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'tagId', label: 'Tag', type: 'omnichannelTag' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.tagId', label: 'Tag id' },
      { key: 'trigger.tagName', label: 'Tag name' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.contact_tag_removed',
    label: 'Contact tag removed',
    description: 'Fires when a tag is removed from a contact, optionally for one tag.',
    icon: 'Tag',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'tagId', label: 'Tag', type: 'omnichannelTag' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.tagId', label: 'Tag id' },
      { key: 'trigger.tagName', label: 'Tag name' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.contact_field_changed',
    label: 'Contact field updated',
    description: 'Fires when a registered custom field on a contact changes.',
    icon: 'PencilLine',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'fieldKey', label: 'Field', type: 'omnichannelContactField', required: true },
      { key: 'newValue', label: 'New value', type: 'text' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.fieldKey', label: 'Field key' },
      { key: 'trigger.fromValue', label: 'From value' },
      { key: 'trigger.toValue', label: 'To value' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.lifecycle_changed',
    label: 'Lifecycle updated',
    description: 'Fires when a contact moves between lifecycle stages.',
    icon: 'Activity',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'fromStageId', label: 'From stage', type: 'omnichannelLifecycleStage' },
      { key: 'toStageId', label: 'To stage', type: 'omnichannelLifecycleStage' },
      TRIGGER_ONCE_PER_CONTACT_FIELD,
    ],
    outputs: [
      ...OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS,
      { key: 'trigger.fromStatus', label: 'From stage' },
      { key: 'trigger.toStatus', label: 'To stage' },
      { key: 'trigger.toStageLabel', label: 'To stage label' },
    ],
  },
  {
    kind: 'trigger',
    type: 'omnichannel.broadcast_completed',
    label: 'Broadcast completed',
    description: 'Fires when a broadcast finishes sending.',
    icon: 'Megaphone',
    category: 'Triggers',
    module: 'omnichannel',
    fields: [{ key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' }],
    outputs: [
      { key: 'trigger.broadcastId', label: 'Broadcast id' },
      { key: 'trigger.broadcastName', label: 'Broadcast name' },
      { key: 'trigger.sent', label: 'Sent count', type: 'number' },
      { key: 'trigger.failed', label: 'Failed count', type: 'number' },
    ],
  },
];

export const ACTION_CATALOG: ActionCatalogEntry[] = [
  {
    kind: 'action',
    type: 'email.send',
    label: 'Send email',
    description: 'Render a template and enqueue it to the outbox.',
    icon: 'Mail',
    category: 'Actions',
    requiresConnection: 'email',
    fields: [
      {
        key: 'mode',
        label: 'Email type',
        type: 'select',
        options: [
          { value: 'template', label: 'Use a template' },
          { value: 'custom', label: 'Write a custom email' },
        ],
      },
      {
        key: 'templateId',
        label: 'Template',
        type: 'template',
        required: true,
        showWhen: { field: 'mode', value: 'template' },
      },
      {
        key: 'subject',
        label: 'Subject',
        type: 'text',
        required: true,
        mergeable: true,
        showWhen: { field: 'mode', value: 'custom' },
      },
      {
        key: 'body',
        label: 'Body',
        type: 'textarea',
        required: true,
        mergeable: true,
        showWhen: { field: 'mode', value: 'custom' },
      },
      {
        key: 'to',
        label: 'To',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.input.email }}',
      },
      {
        key: 'subjectOverride',
        label: 'Subject override',
        type: 'text',
        mergeable: true,
        showWhen: { field: 'mode', value: 'template' },
      },
    ],
    outputs: [
      { key: 'messageId', label: 'Message id' },
      { key: 'status', label: 'Enqueue status' },
    ],
  },
  {
    kind: 'action',
    type: 'storage.put',
    label: 'Store a file',
    description: 'Write content to storage and output its URL + metadata.',
    icon: 'HardDriveUpload',
    category: 'Actions',
    requiresConnection: 'storage',
    fields: [
      {
        key: 'key',
        label: 'Storage key',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: 'reports/{{ trigger.record.id }}.txt',
      },
      { key: 'content', label: 'Content', type: 'textarea', required: true, mergeable: true },
    ],
    outputs: [
      { key: 'url', label: 'URL' },
      { key: 'key', label: 'Key' },
      { key: 'size', label: 'Size (bytes)' },
      { key: 'mime', label: 'MIME type' },
    ],
  },
  {
    kind: 'action',
    type: 'storage.get',
    label: 'Resolve a file',
    description: 'Resolve a stored key to a URL + metadata (no bytes loaded).',
    icon: 'HardDriveDownload',
    category: 'Actions',
    requiresConnection: 'storage',
    fields: [
      { key: 'key', label: 'Storage key', type: 'text', required: true, mergeable: true },
    ],
    outputs: [
      { key: 'url', label: 'URL' },
      { key: 'size', label: 'Size (bytes)' },
      { key: 'mime', label: 'MIME type' },
    ],
  },
  {
    kind: 'action',
    type: 'storage.delete',
    label: 'Delete a file',
    description: 'Permanently delete a stored object by key.',
    icon: 'Trash2',
    category: 'Actions',
    requiresConnection: 'storage',
    destructive: true,
    fields: [
      { key: 'key', label: 'Storage key', type: 'text', required: true, mergeable: true },
    ],
    outputs: [{ key: 'deleted', label: 'Deleted', type: 'boolean' }],
  },
  {
    kind: 'action',
    type: 'entity.transition_status',
    label: 'Change status',
    description: "Move a record to a status through its state machine.",
    icon: 'ArrowLeftRight',
    category: 'Actions',
    destructive: true,
    fields: [
      { key: 'entityType', label: 'Entity', type: 'entity', required: true, entityFilter: 'status' },
      {
        key: 'recordId',
        label: 'Record',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.record.id }}',
      },
      { key: 'toStatus', label: 'Move to status', type: 'status', required: true },
    ],
    outputs: [
      { key: 'status', label: 'New status' },
      { key: 'recordId', label: 'Record id' },
    ],
  },
  {
    kind: 'action',
    type: 'entity.update',
    label: 'Update a record',
    description: 'Patch fields on a record of the chosen entity.',
    icon: 'PencilLine',
    category: 'Actions',
    destructive: true,
    fields: [
      { key: 'entityType', label: 'Entity', type: 'entity', required: true },
      {
        key: 'recordId',
        label: 'Record',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.record.id }}',
      },
      { key: 'assignments', label: 'Set fields', type: 'assignments', required: true },
    ],
    outputs: [{ key: 'recordId', label: 'Record id' }],
  },
  {
    kind: 'action',
    type: 'omnichannel.get_contact',
    label: 'Get Contact',
    description: 'Load a contact by id into the workflow context.',
    icon: 'UserRound',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
    ],
    outputs: [
      { key: 'id', label: 'Contact id' },
      { key: 'name', label: 'Name' },
      { key: 'phone', label: 'Phone' },
      { key: 'email', label: 'Email' },
      { key: 'workspaceId', label: 'Workspace id' },
      { key: 'statusId', label: 'Status id' },
      { key: 'status', label: 'Status' },
    ],
  },
  {
    kind: 'action',
    type: 'hub_connector.customer_view',
    label: 'Hub customer availability',
    description: 'What one customer of a hub sees: in stock, incoming, and price when the hub shows it.',
    icon: 'Database',
    category: 'Actions',
    module: 'hub_connector',
    fields: [
      { key: 'hubCode', label: 'Hub code', type: 'text', required: true, mergeable: true },
      { key: 'customerCode', label: 'Customer code', type: 'text', required: true, mergeable: true },
      { key: 'productCodes', label: 'Product codes', type: 'text', mergeable: true },
      { key: 'offset', label: 'Start from', type: 'text', mergeable: true },
    ],
    outputs: [
      { key: 'customerName', label: 'Customer name' },
      { key: 'total', label: 'Total products' },
      { key: 'inStockCount', label: 'In stock count' },
      { key: 'summary', label: 'Reply text' },
      { key: 'nextOffset', label: 'Next start' },
    ],
  },
  {
    kind: 'action',
    type: 'hub_connector.sync_now',
    label: 'Sync hub stock now',
    description: 'Run the CRM stock feed sync now.',
    icon: 'ArrowLeftRight',
    category: 'Actions',
    module: 'hub_connector',
    fields: [],
    outputs: [
      { key: 'products', label: 'Products synced' },
      { key: 'queued', label: 'Updates queued' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.send_message',
    label: 'Send Message',
    description: 'Send a text or approved-template reply into a conversation.',
    icon: 'Send',
    category: 'Actions',
    module: 'omnichannel',
    ports: ['out', 'failed'],
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      {
        key: 'mode',
        label: 'Message type',
        type: 'select',
        options: [
          { value: 'text', label: 'Text message' },
          { value: 'template', label: 'Approved template' },
          { value: 'file', label: 'File' },
        ],
      },
      {
        key: 'message',
        label: 'Message',
        type: 'textarea',
        required: true,
        mergeable: true,
        showWhen: { field: 'mode', value: 'text' },
      },
      {
        key: 'templateId',
        label: 'Template',
        type: 'whatsappTemplate',
        required: true,
        showWhen: { field: 'mode', value: 'template' },
      },
      {
        key: 'templateVariables',
        label: 'Template variables',
        type: 'templateParams',
        showWhen: { field: 'mode', value: 'template' },
      },
      {
        key: 'file',
        label: 'File',
        type: 'omnichannelFile',
        required: true,
        mergeable: true,
        showWhen: { field: 'mode', value: 'file' },
      },
      {
        key: 'caption',
        label: 'Caption',
        type: 'textarea',
        mergeable: true,
        showWhen: { field: 'mode', value: 'file' },
      },
      { key: 'channelId', label: 'Channel', type: 'omnichannelChannel' },
    ],
    outputs: [
      { key: 'messageId', label: 'Message id' },
      { key: 'status', label: 'Send status' },
      { key: 'error', label: 'Failure reason' },
    ],
  },
  // ---- plan 31 (omnichannel workflow parity) - simple steps ----
  {
    kind: 'action',
    type: 'omnichannel.add_tag',
    replacedBy: 'omnichannel.update_tags',
    label: 'Add tag',
    description: 'Add a tag to a contact.',
    icon: 'Tag',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'tagId', label: 'Tag', type: 'omnichannelTag', required: true },
    ],
    outputs: [
      { key: 'tags', label: 'Tags' },
      { key: 'changed', label: 'Changed', type: 'boolean' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.remove_tag',
    replacedBy: 'omnichannel.update_tags',
    label: 'Remove tag',
    description: 'Remove a tag from a contact.',
    icon: 'Tag',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'tagId', label: 'Tag', type: 'omnichannelTag', required: true },
    ],
    outputs: [
      { key: 'tags', label: 'Tags' },
      { key: 'changed', label: 'Changed', type: 'boolean' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.update_tags',
    label: 'Update tags',
    description: 'Add and remove tags on a contact.',
    icon: 'Tags',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'addTagIds', label: 'Add tags', type: 'omnichannelTags' },
      { key: 'removeTagIds', label: 'Remove tags', type: 'omnichannelTags' },
    ],
    outputs: [
      { key: 'tags', label: 'Tags' },
      { key: 'changed', label: 'Changed' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.update_field',
    label: 'Update contact field',
    description: 'Set or clear a registered custom field on a contact.',
    icon: 'PencilLine',
    category: 'Actions',
    module: 'omnichannel',
    destructive: true,
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'fieldKey', label: 'Field', type: 'omnichannelContactField', required: true },
      { key: 'value', label: 'Value', type: 'text', mergeable: true },
      { key: 'clear', label: 'Clear the field', type: 'boolean' },
    ],
    outputs: [
      { key: 'fieldKey', label: 'Field key' },
      { key: 'value', label: 'Value' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.update_lifecycle',
    label: 'Update lifecycle',
    description: 'Move a contact to a lifecycle stage through its state machine.',
    icon: 'Activity',
    category: 'Actions',
    module: 'omnichannel',
    destructive: true,
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'toStageId', label: 'Move to stage', type: 'omnichannelLifecycleStage', required: true },
    ],
    outputs: [
      { key: 'fromStageId', label: 'From stage id' },
      { key: 'toStageId', label: 'To stage id' },
      { key: 'stageLabel', label: 'Stage label' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.open_conversation',
    label: 'Open conversation',
    description: 'Reopen a closed or snoozed conversation.',
    icon: 'FolderOpen',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
    ],
    outputs: [
      { key: 'status', label: 'Status' },
      { key: 'changed', label: 'Changed', type: 'boolean' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.close_conversation',
    label: 'Close conversation',
    description: 'Close a conversation with a reason and an optional note.',
    icon: 'FolderX',
    category: 'Actions',
    module: 'omnichannel',
    destructive: true,
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'closeReasonId', label: 'Close reason', type: 'omnichannelCloseReason', required: true },
      { key: 'note', label: 'Note', type: 'textarea', mergeable: true },
    ],
    outputs: [
      { key: 'status', label: 'Status' },
      { key: 'closeReasonId', label: 'Close reason id' },
    ],
  },
  {
    // The host app assigns (ecohub-nextjs #1471); offered only where the host
    // lists its staff (`BuilderAdapter.staff`). Mirrors the server catalog.
    kind: 'action',
    type: 'omnichannel.assign_to',
    label: 'Assign to',
    description: 'Ask the host app to assign the chat to a person, or to clear the assignee.',
    icon: 'UserCheck',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      {
        key: 'mode',
        label: 'Assign to',
        type: 'select',
        required: true,
        options: [
          { value: 'user', label: 'A named person' },
          { value: 'round_robin', label: 'Take turns' },
          { value: 'least_open', label: 'Fewest open chats' },
          { value: 'lead_owner', label: 'Lead owner' },
          { value: 'unassign', label: 'Unassign' },
          { value: 'ai_agent', label: 'An AI agent' },
        ],
      },
      {
        key: 'staffId',
        label: 'Person',
        type: 'hostStaff',
        required: true,
        showWhen: { field: 'mode', value: 'user' },
      },
      {
        key: 'staffIds',
        label: 'People',
        type: 'hostStaffList',
        required: true,
        showWhen: { field: 'mode', value: ['round_robin', 'least_open'] },
      },
      {
        key: 'agentId',
        label: 'AI agent',
        type: 'hostAiAgent',
        required: true,
        showWhen: { field: 'mode', value: 'ai_agent' },
      },
      {
        key: 'alsoFromPerson',
        label: 'Also when a person has this chat',
        type: 'boolean',
        showWhen: { field: 'mode', value: 'ai_agent' },
      },
    ],
    outputs: [
      { key: 'staffId', label: 'Person id' },
      { key: 'staffName', label: 'Person name' },
      { key: 'assigned', label: 'Was anyone assigned', type: 'boolean' },
      { key: 'changed', label: 'Changed', type: 'boolean' },
      { key: 'skippedStaff', label: 'Skipped people' },
      { key: 'agentName', label: 'AI agent name' },
      { key: 'whyNot', label: 'Why not' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.add_comment',
    label: 'Add comment',
    description: 'Write an internal note on the conversation (not sent to the contact).',
    icon: 'MessageSquareText',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'body', label: 'Comment', type: 'textarea', required: true, mergeable: true },
    ],
    outputs: [{ key: 'messageId', label: 'Message id' }],
  },
  {
    kind: 'action',
    type: 'omnichannel.ask_question',
    label: 'Ask a question',
    description: 'Send a message and wait for the contact to answer.',
    icon: 'HelpCircle',
    category: 'Actions',
    module: 'omnichannel',
    ports: ['answer', 'invalid', 'timeout', 'failed'],
    requiresSerialized: true,
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      {
        key: 'mode',
        label: 'Message type',
        type: 'select',
        options: [
          { value: 'text', label: 'Text message' },
          { value: 'template', label: 'Approved template' },
        ],
      },
      {
        key: 'message',
        label: 'Message',
        type: 'textarea',
        required: true,
        mergeable: true,
        showWhen: { field: 'mode', value: 'text' },
      },
      {
        key: 'templateId',
        label: 'Template',
        type: 'whatsappTemplate',
        required: true,
        showWhen: { field: 'mode', value: 'template' },
      },
      {
        key: 'templateVariables',
        label: 'Template variables',
        type: 'templateParams',
        showWhen: { field: 'mode', value: 'template' },
      },
      {
        key: 'answerType',
        label: 'Answer type',
        type: 'select',
        required: true,
        options: [
          { value: 'text', label: 'Text' },
          { value: 'choice', label: 'Choice' },
          { value: 'number', label: 'Number' },
          { value: 'email', label: 'Email' },
          { value: 'phone', label: 'Phone' },
          { value: 'date', label: 'Date' },
          { value: 'link', label: 'Link' },
          { value: 'rating', label: 'Rating (1 to 5)' },
          { value: 'location', label: 'Location' },
        ],
      },
      {
        key: 'choices',
        label: 'Choices',
        type: 'choiceList',
        required: true,
        showWhen: { field: 'answerType', value: 'choice' },
      },
      {
        key: 'minValue',
        label: 'Lowest number',
        type: 'text',
        showWhen: { field: 'answerType', value: 'number' },
      },
      {
        key: 'maxValue',
        label: 'Highest number',
        type: 'text',
        showWhen: { field: 'answerType', value: 'number' },
      },
      {
        key: 'retryLimit',
        label: 'Retry limit',
        type: 'select',
        options: [
          { value: '0', label: '0' },
          { value: '1', label: '1' },
          { value: '2', label: '2' },
          { value: '3', label: '3' },
        ],
      },
      { key: 'retryMessage', label: 'Re-ask message', type: 'textarea', mergeable: true },
      { key: 'timeoutValue', label: 'Timeout', type: 'text', required: true },
      {
        key: 'timeoutUnit',
        label: 'Timeout unit',
        type: 'select',
        required: true,
        options: [
          { value: 'seconds', label: 'Seconds' },
          { value: 'minutes', label: 'Minutes' },
          { value: 'hours', label: 'Hours' },
          { value: 'days', label: 'Days' },
        ],
      },
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace' },
      { key: 'saveFieldKey', label: 'Save answer to', type: 'omnichannelContactField' },
      { key: 'saveTagId', label: 'Add tag', type: 'omnichannelTag' },
    ],
    outputs: [
      { key: 'answer', label: 'Answer' },
      { key: 'answerRaw', label: 'Answer (raw message)' },
      { key: 'answerKey', label: 'Answer key' },
      { key: 'timedOut', label: 'Timed out', type: 'boolean' },
      { key: 'reason', label: 'Reason' },
      { key: 'error', label: 'Failure reason' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.wait',
    label: 'Wait',
    description: 'Pause the run for a fixed duration before continuing.',
    icon: 'Clock',
    category: 'Logic',
    module: 'omnichannel',
    fields: [
      { key: 'waitValue', label: 'Duration', type: 'text', required: true },
      {
        key: 'waitUnit',
        label: 'Duration unit',
        type: 'select',
        required: true,
        options: [
          { value: 'seconds', label: 'Seconds' },
          { value: 'minutes', label: 'Minutes' },
          { value: 'hours', label: 'Hours' },
          { value: 'days', label: 'Days' },
        ],
      },
    ],
    outputs: [{ key: 'resumedAt', label: 'Resumed at', type: 'date' }],
  },
  {
    kind: 'action',
    type: 'logic.branch',
    label: 'Branch',
    description: 'Follow the first named path whose rules match, else Else.',
    icon: 'GitBranch',
    category: 'Logic',
    // The other ports are the step's own path ids.
    ports: ['else'],
    fields: [],
    outputs: [{ key: 'path', label: 'Path taken' }],
  },
  {
    kind: 'action',
    type: 'logic.jump',
    label: 'Jump to',
    description:
      'Go back to an earlier step a set number of times, then continue.',
    icon: 'CornerUpLeft',
    category: 'Logic',
    // Going back is the step's config, not an edge.
    ports: ['limit'],
    fields: [],
    outputs: [{ key: 'jumps', label: 'Jumps made', type: 'number' }],
  },
  {
    kind: 'action',
    type: 'omnichannel.date_range',
    label: 'Date range',
    description:
      'Branch by whether now is between two dates, in the Business hours time zone.',
    icon: 'CalendarClock',
    category: 'Logic',
    module: 'omnichannel',
    ports: ['inside', 'outside'],
    fields: [
      { key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true },
      { key: 'startAt', label: 'Start', type: 'dateTime', required: true },
      { key: 'endAt', label: 'End', type: 'dateTime', required: true },
    ],
    outputs: [
      { key: 'isInside', label: 'Is inside', type: 'boolean' },
      { key: 'checkedAt', label: 'Checked at', type: 'date' },
      { key: 'timezone', label: 'Timezone' },
    ],
  },
  {
    kind: 'action',
    type: 'omnichannel.business_hours',
    label: 'Business hours',
    description: "Branch the flow by whether a workspace is inside its business hours.",
    icon: 'Clock3',
    category: 'Logic',
    module: 'omnichannel',
    ports: ['inside', 'outside'],
    fields: [{ key: 'workspaceId', label: 'Workspace', type: 'omnichannelWorkspace', required: true }],
    outputs: [
      { key: 'isOpen', label: 'Is open', type: 'boolean' },
      { key: 'checkedAt', label: 'Checked at', type: 'date' },
      { key: 'timezone', label: 'Timezone' },
    ],
  },
  {
    kind: 'action',
    type: 'workflow.trigger',
    label: 'Trigger another workflow',
    description: 'Start another published workflow for this contact.',
    icon: 'Workflow',
    category: 'Actions',
    fields: [
      { key: 'workflowId', label: 'Workflow', type: 'workflowRef', required: true },
      { key: 'values', label: 'Values to pass', type: 'keyValue', mergeable: true },
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      { key: 'payload', label: 'Payload (JSON)', type: 'textarea', mergeable: true },
    ],
    outputs: [
      { key: 'runId', label: 'Run id' },
      { key: 'workflowId', label: 'Workflow id' },
      { key: 'workflowName', label: 'Workflow name' },
    ],
  },
  {
    kind: 'action',
    type: 'http.request',
    label: 'HTTP request',
    description: 'Call an external HTTPS endpoint and capture the response.',
    icon: 'Globe',
    category: 'Actions',
    permission: 'workflows.http',
    ports: ['out', 'failed'],
    fields: [
      {
        key: 'method',
        label: 'Method',
        type: 'select',
        required: true,
        options: [
          { value: 'GET', label: 'GET' },
          { value: 'HEAD', label: 'HEAD' },
          { value: 'POST', label: 'POST' },
          { value: 'PUT', label: 'PUT' },
          { value: 'PATCH', label: 'PATCH' },
          { value: 'DELETE', label: 'DELETE' },
        ],
      },
      { key: 'url', label: 'URL', type: 'text', required: true, mergeable: true, placeholder: 'https://…' },
      { key: 'headers', label: 'Headers', type: 'keyValue' },
      {
        key: 'bodyMode',
        label: 'Body',
        type: 'select',
        options: [
          { value: 'none', label: 'No body' },
          { value: 'json', label: 'JSON' },
          { value: 'text', label: 'Text' },
          { value: 'form', label: 'Form encoded' },
          { value: 'xml', label: 'XML' },
        ],
      },
      {
        key: 'body',
        label: 'Body content',
        type: 'textarea',
        mergeable: true,
        showWhen: { field: 'bodyMode', value: ['json', 'text', 'xml'] },
      },
      {
        key: 'formFields',
        label: 'Form fields',
        type: 'keyValue',
        showWhen: { field: 'bodyMode', value: 'form' },
      },
      {
        key: 'timeoutSeconds',
        label: 'Timeout (seconds)',
        type: 'select',
        options: [
          { value: '5', label: '5' },
          { value: '10', label: '10' },
          { value: '20', label: '20' },
          { value: '30', label: '30' },
        ],
      },
    ],
    outputs: [
      { key: 'statusCode', label: 'Status code', type: 'number' },
      { key: 'ok', label: 'Ok', type: 'boolean' },
      { key: 'body', label: 'Body' },
      { key: 'json', label: 'JSON (dotted path)' },
      { key: 'durationMs', label: 'Duration (ms)', type: 'number' },
      { key: 'error', label: 'Failure reason' },
    ],
  },
  {
    // Plan 28 S3 (roadmap A8, D-A8-5) - mirrors the backend ActionDef in
    // `modules/omnichannel/workflow_nodes.py` field-for-field (tester D1: the
    // backend registered it, the palette could not find it). `teamId` is the
    // generic `team` field type (core `team_capabilities.py` option provider).
    // Plan 31 (A5) merge folds in a THIRD `round_robin` mode - picks across
    // the CONTACT'S OWN workspace roster; no extra config field (the
    // workspace is resolved from the contact at run time).
    kind: 'action',
    type: 'omnichannel.assign_conversation',
    label: 'Assign Conversation',
    description:
      "Assign a conversation to a user, a team, round-robin across the contact's own workspace, or unassign it.",
    icon: 'UserRoundCog',
    category: 'Actions',
    module: 'omnichannel',
    fields: [
      {
        key: 'contactId',
        label: 'Contact',
        type: 'text',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.contact.id }}',
      },
      {
        key: 'mode',
        label: 'Assign to',
        type: 'select',
        required: true,
        options: [
          { value: 'user', label: 'A user' },
          { value: 'team', label: 'A team' },
          { value: 'round_robin', label: 'Round robin' },
          { value: 'unassign', label: 'Unassign' },
        ],
      },
      {
        key: 'userId',
        label: 'User',
        type: 'text',
        required: true,
        mergeable: true,
        showWhen: { field: 'mode', value: 'user' },
      },
      { key: 'teamId', label: 'Team', type: 'team', required: true, showWhen: { field: 'mode', value: 'team' } },
      {
        key: 'strategy',
        label: 'Strategy',
        type: 'select',
        showWhen: { field: 'mode', value: 'team' },
        options: [
          { value: 'default', label: "Team's saved strategy" },
          { value: 'round_robin', label: 'Round robin' },
          { value: 'least_open', label: 'Least open' },
        ],
      },
    ],
    outputs: [
      { key: 'assignedUserId', label: 'Assigned user id' },
      { key: 'assignedTeamId', label: 'Assigned team id' },
      { key: 'assigned', label: 'Assigned', type: 'boolean' },
    ],
  },
  {
    kind: 'action',
    type: 'ai_agent.run',
    label: 'AI Agent',
    description: 'Send content to an AI agent and capture structured output.',
    icon: 'Sparkles',
    category: 'Actions',
    fields: [
      { key: 'agentId', label: 'Agent', type: 'aiAgent', required: true },
      {
        key: 'instructions',
        label: 'Instructions',
        type: 'textarea',
        required: true,
        mergeable: true,
      },
      {
        key: 'inputText',
        label: 'Message',
        type: 'textarea',
        required: true,
        mergeable: true,
        placeholder: '{{ trigger.message.text }}',
      },
      { key: 'outputParams', label: 'Output parameters', type: 'outputSchema', required: true },
      { key: 'clarificationOutputKey', label: 'Clarification output', type: 'clarificationOutput' },
    ],
    // Dynamic - the drawer lists config.outputParams as nodes.<id>.<key>.
    outputs: [],
  },
  {
    kind: 'action',
    type: 'ai_agent.clear_state',
    label: 'Clear Agent State',
    description: 'Clear retained values from an earlier AI Agent.',
    icon: 'Eraser',
    category: 'Actions',
    fields: [
      { key: 'agentNodeId', label: 'Agent', type: 'agentNode', required: true },
    ],
    outputs: [
      { key: 'cleared', label: 'Cleared' },
      { key: 'previousRevision', label: 'Previous revision' },
    ],
  },
  {
    kind: 'action',
    type: 'ai_agent.read_state',
    label: 'Read Agent State',
    // Identifies WHAT it is, not how to use it (foolproof-UI).
    description: 'Read the current saved values from an earlier AI Agent.',
    icon: 'BookOpen',
    category: 'Actions',
    fields: [
      { key: 'agentNodeId', label: 'Agent', type: 'agentNode', required: true },
    ],
    // Outputs are DYNAMIC: the drawer lists the selected agent's stateful
    // fields as nodes.<id>.<field> plus the reserved stateRevision /
    // pendingField / exists diagnostics (see readStateOutputParams).
    outputs: [],
  },
  {
    kind: 'action',
    type: 'redis.command',
    label: 'Redis',
    description: 'Read or mutate a value in the workflow data store.',
    icon: 'Database',
    category: 'Actions',
    destructiveWhen: { field: 'operation', values: ['set', 'delete', 'increment', 'list_push', 'list_pop'] },
    fields: [
      {
        key: 'operation',
        label: 'Operation',
        type: 'select',
        options: [
          { value: 'get', label: 'Get' },
          { value: 'set', label: 'Set' },
          { value: 'delete', label: 'Delete' },
          { value: 'increment', label: 'Increment' },
          { value: 'list_push', label: 'List Push' },
          { value: 'list_pop', label: 'List Pop' },
          { value: 'list_length', label: 'List Length' },
        ],
      },
      { key: 'key', label: 'Key', type: 'text', required: true, mergeable: true },
      { key: 'value', label: 'Value', type: 'text', required: true, mergeable: true, showWhen: { field: 'operation', value: 'set' } },
      { key: 'amount', label: 'Amount', type: 'text', required: true, mergeable: true, showWhen: { field: 'operation', value: 'increment' } },
      { key: 'value', label: 'Value', type: 'text', required: true, mergeable: true, showWhen: { field: 'operation', value: 'list_push' } },
      {
        key: 'end',
        label: 'List end',
        type: 'select',
        options: [{ value: 'left', label: 'Left' }, { value: 'right', label: 'Right' }],
        showWhen: { field: 'operation', value: 'list_push' },
      },
      {
        key: 'end',
        label: 'List end',
        type: 'select',
        options: [{ value: 'left', label: 'Left' }, { value: 'right', label: 'Right' }],
        showWhen: { field: 'operation', value: 'list_pop' },
      },
      { key: 'ttlSeconds', label: 'TTL seconds', type: 'text', mergeable: true, showWhen: { field: 'operation', value: 'set' } },
    ],
    outputs: [{ key: 'value', label: 'Value' }, { key: 'deleted', label: 'Deleted', type: 'boolean' }, { key: 'length', label: 'Length', type: 'number' }],
  },
  {
    kind: 'action',
    type: 'code.run',
    label: 'Code',
    description: 'Transform mapped values with restricted Python.',
    icon: 'Code2',
    category: 'Actions',
    permission: 'workflows.code',
    fields: [
      { key: 'language', label: 'Language', type: 'select', options: [{ value: 'python', label: 'Python' }], required: true },
      { key: 'source', label: 'Python', type: 'code', required: true },
      { key: 'inputs', label: 'Input mappings', type: 'codeInputs' },
      { key: 'outputs', label: 'Output parameters', type: 'outputSchema', required: true },
      { key: 'capabilities', label: 'Runtime capabilities', type: 'codeCapabilities' },
    ],
    outputs: [],
  },
];

/** The IF node (built-in - D8). One catalog row so the palette/createNode/node
 * card treat it uniformly; its config (the rule tree) renders specially. */
export const IF_CATALOG: IfCatalogEntry[] = [
  {
    kind: 'if',
    type: 'if',
    label: 'Condition',
    description: 'Branch the flow - matching runs take the true path.',
    icon: 'GitBranch',
    category: 'Logic',
    fields: [],
    outputs: [],
  },
];

const FIXED_CATALOG: NodeCatalogEntry[] = [...TRIGGER_CATALOG, ...ACTION_CATALOG, ...IF_CATALOG];

/** The catalog the editor reads. The shared service's own pages keep the fixed
 * list above; a host that installs the builder package replaces it once with
 * the server's `GET /workflows/catalog`, so a node type added on the server
 * reaches that host without a package release. One catalog per page: the
 * server a page talks to is the only source of truth for its node types. */
let activeCatalog: NodeCatalogEntry[] = FIXED_CATALOG;

export function setNodeCatalog(entries: NodeCatalogEntry[] | null): void {
  activeCatalog = entries ?? FIXED_CATALOG;
}

export function triggerCatalog(): TriggerCatalogEntry[] {
  return activeCatalog.filter((e): e is TriggerCatalogEntry => e.kind === 'trigger');
}

export function actionCatalog(): ActionCatalogEntry[] {
  return activeCatalog.filter((e): e is ActionCatalogEntry => e.kind === 'action');
}

export function ifCatalog(): IfCatalogEntry[] {
  return activeCatalog.filter((e): e is IfCatalogEntry => e.kind === 'if');
}

export function catalogEntry(type: string): NodeCatalogEntry | undefined {
  return activeCatalog.find((e) => e.type === type);
}

/** True when the entry declares a `permission` (e.g. `workflows.code` on
 * Code, `workflows.http` on HTTP request) the caller does not hold - the ONE
 * gate every permission-restricted node type shares (plan 31 S3
 * generalization: a THIRD gated action needs no new per-call-site check,
 * only one more entry in the caller's `deniedNodePermissions` set). */
export function isPermissionDenied(
  entry: NodeCatalogEntry | undefined,
  denied: ReadonlySet<string>,
): boolean {
  return Boolean(
    entry && 'permission' in entry && entry.permission && denied.has(entry.permission),
  );
}

/** Builds the denied-permission set from the caller's boolean permission
 * flags (`can('workflows.code')`, `can('workflows.http')`) - the single spot
 * every canvas/palette/drawer consumer derives its `isPermissionDenied` input
 * from, so a new gated permission is a one-line addition here. */
export function deniedNodePermissions(flags: {
  code?: boolean;
  http?: boolean;
}): ReadonlySet<string> {
  const denied = new Set<string>();
  if (!flags.code) denied.add('workflows.code');
  if (!flags.http) denied.add('workflows.http');
  return denied;
}

export function isTriggerType(type: string): boolean {
  return activeCatalog.some((e) => e.kind === 'trigger' && e.type === type);
}

/** Whether `entry`'s type is backend-registered TODAY (plan 31 S3 review
 * B-4) - the palette (and every quick-replace picker: the drawer's Node
 * type SearchSelect, the canvas right-click Replace menu) filters
 * `TRIGGER_CATALOG`/`ACTION_CATALOG` down to `registeredNodeTypes` (from
 * `GET /workflows/metadata`) so a node with no backend `ActionDef`/
 * `TriggerDef` yet is OMITTED entirely rather than shown-then-disabled
 * (foolproof-UI - the S4/S5 ask_question/wait/business_hours/http.request
 * entries ship in the frontend catalog ahead of their backend executor by
 * design, per the plan's slice order). The IF node is exempt - it is a
 * structural kind the executor branches on directly, never a registry
 * entry, matching the backend publish gate's own IF exemption
 * (`schemas.py definition_issues`). `registeredNodeTypes` undefined (the
 * metadata hasn't loaded yet) is treated as "nothing confirmed yet" -
 * same convention as `useInstalledModules().isActive` defaulting to false
 * pre-load - never show a node type before we know the backend can run it. */
/** Update lifecycle's "Remove stage" choice; the backend's `REMOVE_STAGE`. */
export const REMOVE_STAGE = '__no_stage__';

/** A step another one replaced, where the server offers that one. */
export function isRetiredNodeType(
  entry: NodeCatalogEntry,
  registeredNodeTypes: readonly string[] | undefined,
): boolean {
  if (entry.kind !== 'action' || !entry.replacedBy) return false;
  return Boolean(registeredNodeTypes?.includes(entry.replacedBy));
}

/** A step that picks the host app's staff needs a host that lists them. */
export function needsHostStaff(entry: NodeCatalogEntry): boolean {
  // An optional staff filter (a trigger's "Assignee") does not make the node need one.
  return entry.fields.some(
    (f) => f.required && (f.type === 'hostStaff' || f.type === 'hostStaffList'),
  );
}

/** The choices of a select that ask for one of the host's AI agents: they need
 * a host that lists them. */
export function aiAgentChoices(entry: NodeCatalogEntry, selectKey: string): string[] {
  return entry.fields.flatMap((f) =>
    f.type === 'hostAiAgent' && f.showWhen?.field === selectKey ? f.showWhen.value : [],
  );
}

export function isNodeTypeRegistered(
  entry: NodeCatalogEntry | undefined,
  registeredNodeTypes: readonly string[] | undefined,
): boolean {
  if (!entry) return false;
  if (entry.kind === 'if') return true;
  if (!registeredNodeTypes) return false;
  return registeredNodeTypes.includes(entry.type);
}
