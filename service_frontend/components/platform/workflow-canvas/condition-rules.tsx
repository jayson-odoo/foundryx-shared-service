'use client';

import { useEffect, useState } from 'react';
import { RuleBuilder } from '@/components/platform/rule-builder';
import type { RuleFact, RuleFactType, RuleGroup } from '@/types/rules';
import type { WorkflowDefinition, WorkflowMetadata } from '@/types/workflows';
import {
  useBuilderAdapter,
  type HostContactField,
  type HostStaffMember,
} from './builder-adapter';

/** A field key the host app owns; the server reads it through the host. */
const HOST_KEY_PREFIX = 'ecohub:';
const FIELD_PREFIX = 'contact.field.';
const ASSIGNED = 'contact.assigned';
const ASSIGNEE = 'contact.assigneeStaffId';

const HOST_TYPES: Record<NonNullable<HostContactField['type']>, RuleFactType> =
  {
    text: 'string',
    number: 'number',
    date: 'date',
    boolean: 'boolean',
    list: 'enum',
  };

/**
 * The customer values a rule can compare, read when the step runs
 * (ecohub-nextjs #1475). The server lists its own; the host's people and fields
 * come from the adapter, and only when the server says the host can be asked.
 * `null` while the host's lists load, so a saved rule never shows as unknown.
 */
function useContactFacts(
  doc: WorkflowDefinition,
  metadata: WorkflowMetadata,
): RuleFact[] | null {
  const { contactFields, staff, notifyError } = useBuilderAdapter();
  // A finished broadcast is about no one customer.
  const hasContact = !doc.nodes.some(
    (n) => n.type === 'omnichannel.broadcast_completed',
  );
  const offered = hasContact ? (metadata.contactFacts ?? []) : [];
  const readsHost = offered.some((f) => f.key === ASSIGNED);
  const [host, setHost] = useState<{
    fields: HostContactField[];
    staff: HostStaffMember[];
  } | null>(null);

  useEffect(() => {
    if (!readsHost) return;
    let current = true;
    const load = <T,>(list: Promise<T[]> | undefined, failure: string) =>
      (list ?? Promise.resolve<T[]>([])).catch(() => {
        if (current) notifyError(failure);
        return [] as T[];
      });
    Promise.all([
      load(contactFields?.list(), 'The contact fields could not be loaded.'),
      load(staff?.list(), 'The staff list could not be loaded.'),
    ]).then(([fields, people]) => {
      if (current) setHost({ fields, staff: people });
    });
    return () => {
      current = false;
    };
    // `notifyError` is a fresh function per render; the lists are read once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readsHost, contactFields, staff]);

  if (readsHost && host === null) return null;

  const contact = (
    key: string,
    label: string,
    type: RuleFactType,
    options?: RuleFact['options'],
    group = 'Contact',
  ): RuleFact => ({
    key,
    label,
    type,
    options,
    source: 'contact',
    sourceLabel: group,
  });

  const facts: RuleFact[] = [];
  for (const f of offered) {
    // A host with its own field list has it in place of the workspace's.
    if (contactFields && f.key.startsWith(FIELD_PREFIX)) continue;
    if (f.key === ASSIGNEE) {
      const people = host?.staff ?? [];
      if (people.length) {
        const options = people.map((s) => ({ value: s.id, label: s.name }));
        facts.push(contact(f.key, f.label, f.type, options));
      }
      continue;
    }
    facts.push(contact(f.key, f.label, f.type, f.options));
  }
  for (const field of (readsHost ? host?.fields : undefined) ?? []) {
    if (!field.key.startsWith(HOST_KEY_PREFIX)) continue;
    facts.push(
      contact(
        `${FIELD_PREFIX}${field.key}`,
        field.label,
        HOST_TYPES[field.type ?? 'text'],
        field.options,
        field.group,
      ),
    );
  }
  return facts;
}

/** A step's rules over what the run knows plus the customer's current data. */
export function ConditionRules({
  runFacts,
  doc,
  metadata,
  value,
  onChange,
  disabled,
}: {
  runFacts: RuleFact[];
  doc: WorkflowDefinition;
  metadata: WorkflowMetadata;
  value: RuleGroup | null;
  onChange: (value: RuleGroup | null) => void;
  disabled: boolean;
}) {
  const contactFacts = useContactFacts(doc, metadata);
  if (contactFacts === null) {
    return <p className="text-xs text-muted-foreground">Loading fields…</p>;
  }
  return (
    <RuleBuilder
      facts={[...runFacts, ...contactFacts]}
      value={value}
      onChange={onChange}
      disabled={disabled}
      emptyAware
      noFactsNote="Connect this step to the trigger first."
    />
  );
}
