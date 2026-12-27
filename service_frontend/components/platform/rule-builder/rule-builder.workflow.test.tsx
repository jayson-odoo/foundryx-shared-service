/**
 * ecohub-nextjs #1473 - a workflow condition offers the operators of the
 * value's type (exists, does not contain, time ago), marks the edited tree
 * `emptyAware`, and leaves every other rule builder as it was.
 */
import { fireEvent, render as rtlRender, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  RULE_OPERATORS,
  WORKFLOW_RULE_OPERATORS,
  type RuleFact,
  type RuleGroup,
} from '@/types/rules';
import { TooltipsProvider } from '@/providers/tooltips-provider';
import { RuleBuilder } from './rule-builder';

const render = (ui: React.ReactElement) =>
  rtlRender(<TooltipsProvider>{ui}</TooltipsProvider>);

const fact = (key: string, type: RuleFact['type']): RuleFact => ({
  key,
  label: key,
  type,
  source: 'trigger',
  sourceLabel: 'Trigger',
});

const tree = (fact: string, operator: string, value: unknown): RuleGroup =>
  ({
    kind: 'group',
    combinator: 'and',
    rules: [{ kind: 'condition', fact, operator, valueKind: 'literal', value }],
  }) as RuleGroup;

const labels = (type: RuleFact['type']) =>
  WORKFLOW_RULE_OPERATORS[type].map((o) => o.label);

describe('workflow condition operators', () => {
  it('adds exists and does not exist to every type', () => {
    for (const type of Object.keys(WORKFLOW_RULE_OPERATORS) as RuleFact['type'][]) {
      expect(labels(type)).toEqual(
        expect.arrayContaining(['exists', 'does not exist']),
      );
    }
    expect(labels('string')).toContain('does not contain');
    expect(labels('date')).toEqual(
      expect.arrayContaining(['more than … ago', 'less than … ago']),
    );
  });

  it('leaves the operators of the other rule builders alone', () => {
    expect(RULE_OPERATORS.string.map((o) => o.value)).toEqual([
      'eq',
      'neq',
      'contains',
      'in',
      'not_in',
    ]);
  });

  it('marks an edited tree emptyAware', () => {
    const onChange = vi.fn();
    render(
      <RuleBuilder
        emptyAware
        facts={[fact('a', 'number')]}
        value={tree('a', 'gt', 10)}
        onChange={onChange}
      />,
    );
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(screen.getByDisplayValue('10'), {
      target: { value: '11' },
    });
    expect(onChange).toHaveBeenLastCalledWith({
      ...tree('a', 'gt', 11),
      emptyAware: true,
    });
  });

  it('does not mark a tree outside a workflow', () => {
    const onChange = vi.fn();
    render(
      <RuleBuilder
        facts={[fact('a', 'number')]}
        value={tree('a', 'gt', 10)}
        onChange={onChange}
      />,
    );
    fireEvent.change(screen.getByDisplayValue('10'), {
      target: { value: '11' },
    });
    expect(onChange).toHaveBeenLastCalledWith(tree('a', 'gt', 11));
  });

  it('asks for an amount and a unit for a time ago', () => {
    const onChange = vi.fn();
    render(
      <RuleBuilder
        emptyAware
        facts={[fact('at', 'date')]}
        value={tree('at', 'older_than', { amount: 2, unit: 'hours' })}
        onChange={onChange}
      />,
    );
    fireEvent.change(screen.getByLabelText('Amount'), {
      target: { value: '3' },
    });
    expect(onChange.mock.lastCall?.[0].rules[0].value).toEqual({
      amount: 3,
      unit: 'hours',
    });
  });

  it('keeps a saved text comparison on a value that is now typed', async () => {
    render(
      <RuleBuilder
        emptyAware
        facts={[fact('a', 'boolean')]}
        value={tree('a', 'eq', 'True')}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByDisplayValue('True')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('combobox', { name: 'Operator' }));
    expect(
      screen.getByRole('option', { name: 'is yes' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'is' })).toBeInTheDocument();
  });
});
