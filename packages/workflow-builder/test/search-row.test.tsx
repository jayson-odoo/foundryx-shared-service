// The search row at the top of a dropdown (#534): it reads as one part of the
// menu, and the row, not the text inside it, shows keyboard focus. jsdom lays
// nothing out and applies no cascade worth trusting, so the winning
// declarations are worked out here from the BUILT stylesheet.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { fireEvent, render, screen, within } from '@testing-library/react';
import postcss from 'postcss';
import { afterEach, describe, expect, it } from 'vitest';
import { WorkflowEditor, createKeyAdapter } from '../dist/index.js';
import type { ServerCatalog } from '../dist/index.js';
import catalog from './fixtures/catalog.json';
import { BASE, WORKFLOW, serviceFetch } from './helpers';

const pkgDir = join(dirname(fileURLToPath(import.meta.url)), '..');
const sheet = postcss.parse(readFileSync(join(pkgDir, 'dist/styles.css'), 'utf8'));

type Specificity = [number, number, number];

const compare = (a: Specificity, b: Specificity) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];

function splitList(list: string): string[] {
  const parts = [''];
  let depth = 0;
  for (let i = 0; i < list.length; i++) {
    const c = list[i];
    if (c === '\\') {
      parts[parts.length - 1] += c + list[++i];
      continue;
    }
    if (c === '(' || c === '[') depth++;
    if (c === ')' || c === ']') depth--;
    if (c === ',' && depth === 0) parts.push('');
    else parts[parts.length - 1] += c;
  }
  return parts;
}

function specificity(selector: string): Specificity {
  const total: Specificity = [0, 0, 0];
  const add = (s: Specificity) => s.forEach((n, i) => (total[i] += n));
  // Escapes are part of a name; blank them so their punctuation is not read.
  let rest = selector.replace(/\\./g, '_');
  const functional = /:(where|is|not|has)\(/;
  for (let m = functional.exec(rest); m; m = functional.exec(rest)) {
    let end = m.index + m[0].length;
    for (let depth = 1; depth > 0; end++) depth += rest[end] === '(' ? 1 : rest[end] === ')' ? -1 : 0;
    const args = splitList(rest.slice(m.index + m[0].length, end - 1)).map(specificity);
    if (m[1] !== 'where') add(args.sort(compare)[args.length - 1]);
    rest = rest.slice(0, m.index) + ' ' + rest.slice(end);
  }
  const count = (re: RegExp) => {
    const found = rest.match(re)?.length ?? 0;
    rest = rest.replace(re, ' ');
    return found;
  };
  total[1] += count(/\[[^\]]*\]/g);
  total[0] += count(/#[\w-]+/g);
  total[2] += count(/::[\w-]+/g);
  total[1] += count(/[.:][\w-]+/g);
  total[2] += count(/(?<![\w-])[a-z][\w-]*/gi);
  return total;
}

/** The winning value of each property on `el`; `media` adds the rules of one media feature. */
function styleOf(el: Element, media?: 'pointer: coarse' | 'forced-colors: active'): Record<string, string> {
  const won: Record<string, { value: string; rank: Specificity; important: boolean }> = {};
  const applies = (at: postcss.AtRule) => Boolean(media) && at.name === 'media' && at.params.includes(media!);

  const set = (prop: string, value: string, rank: Specificity, important: boolean) => {
    const held = won[prop];
    if (held && (held.important !== important ? held.important : compare(held.rank, rank) > 0)) return;
    won[prop] = { value, rank, important };
  };
  const apply = (node: postcss.Container, rank: Specificity) => {
    for (const child of node.nodes ?? []) {
      if (child.type === 'atrule' && applies(child)) apply(child, rank);
      if (child.type !== 'decl') continue;
      const important = Boolean(child.important);
      set(child.prop, child.value, rank, important);
      // The shorthand resets the style the longhand utilities set.
      if (child.prop === 'outline') {
        set('outline-style', /(^|\s)none\b/.test(child.value) ? 'none' : child.value, rank, important);
      }
    }
  };

  const walk = (node: postcss.Container) => {
    for (const child of node.nodes ?? []) {
      if (child.type === 'atrule' && applies(child)) walk(child);
      if (child.type !== 'rule') continue;
      let best: Specificity | undefined;
      for (const selector of child.selectors) {
        if (selector.includes('::')) continue;
        // A focused element is marked, since jsdom does not decide focus-visible.
        const probe = selector.replace(/(?<!\\):focus(-visible)?(?![\w-])/g, '[data-test-focus]');
        let matches = false;
        try {
          matches = el.matches(probe);
        } catch {
          continue;
        }
        const rank = specificity(probe);
        if (matches && (!best || compare(rank, best) > 0)) best = rank;
      }
      if (best) apply(child, best);
    }
  };

  walk(sheet);
  return Object.fromEntries(Object.entries(won).map(([prop, w]) => [prop, w.value]));
}

/** `calc(var(--spacing) * 11)` and `44px` as pixels at a 16px root. */
function px(value: string | undefined): number {
  const steps = /var\(--spacing\)\s*\*\s*([\d.]+)/.exec(value ?? '');
  if (steps) return Number(steps[1]) * 4;
  return value?.endsWith('px') ? parseFloat(value) : NaN;
}

function drawsOutline(style: Record<string, string>): boolean {
  const outline = style['outline-style'] ?? 'none';
  return !/(^|\s)none\b/.test(outline) && !/transparent/.test(outline);
}

const lineColour = (style: Record<string, string>) =>
  style['border-bottom-color'] ?? style['border-block-end-color'] ?? style['border-color'];

/** Opens the operator dropdown of an If / Else condition and returns its search row. */
async function openOperatorSearch() {
  const trigger = WORKFLOW.draftDefinition.nodes[0];
  const stored = {
    ...WORKFLOW,
    draftDefinition: {
      ...WORKFLOW.draftDefinition,
      nodes: [trigger, { id: 'n2', kind: 'if', type: 'if', config: {}, position: { x: 0, y: 160 } }],
      edges: [{ id: 'e1', source: 'n1', target: 'n2' }] as never[],
    },
  };
  const { fetch } = serviceFetch(catalog as unknown as ServerCatalog, stored);
  render(<WorkflowEditor adapter={createKeyAdapter({ basePath: BASE, fetch })} workflowId={WORKFLOW.id} />);
  fireEvent.click(await screen.findByTestId('workflow-node-n2'));
  fireEvent.click(await screen.findByRole('button', { name: /add condition/i }));
  fireEvent.click(await screen.findByRole('combobox', { name: 'Fact' }));
  fireEvent.click(within(await screen.findByRole('listbox')).getByText('Actor email'));
  fireEvent.click(await screen.findByRole('combobox', { name: 'Operator' }));
  const input = await screen.findByPlaceholderText('Search operators…');
  return { input, row: input.closest('[cmdk-input-wrapper]') as HTMLElement };
}

afterEach(() => document.documentElement.removeAttribute('data-fx'));

describe.each([
  ['Foundryx look', true],
  ['old look', false],
])('dropdown search row, %s', (_look, fx) => {
  async function open() {
    if (fx) document.documentElement.setAttribute('data-fx', 'on');
    return openOperatorSearch();
  }

  it('draws no ring around the inner text', async () => {
    const { input } = await open();
    input.setAttribute('data-test-focus', '');
    expect(drawsOutline(styleOf(input))).toBe(false);
  });

  it('shows keyboard focus on the row itself', async () => {
    const { input, row } = await open();
    input.removeAttribute('data-test-focus');
    const atRest = lineColour(styleOf(row));
    input.setAttribute('data-test-focus', '');
    expect(lineColour(styleOf(row))).not.toBe(atRest);
  });

  it('is about as tall as an option row on a computer', async () => {
    const { input } = await open();
    // An option row is 32px (py-1.5 around a 20px line).
    expect(px(styleOf(input).height)).toBeLessThanOrEqual(36);
  });

  it('stays at least 44px high with 16px text on touch', async () => {
    const { input } = await open();
    const style = styleOf(input, 'pointer: coarse');
    expect(Math.max(px(style['min-height']) || 0, px(style.height) || 0)).toBeGreaterThanOrEqual(44);
    const size = /^var\((--text-[\w-]+)\)$/.exec(style['font-size'])?.[1];
    let resolved = style['font-size'];
    if (size) sheet.walkDecls(size, (d) => void (resolved = d.value));
    expect(resolved).toBe('16px');
  });

  // Chromium draws no ellipsis in a focused input, and this one takes focus as
  // the menu opens, so the placeholder has to be drawn by an element beside it.
  it('ends a long placeholder with an ellipsis while the search has focus', async () => {
    const { input, row } = await open();
    input.setAttribute('data-test-focus', '');
    const drawn = within(row).queryByText('Search operators…');
    expect(drawn, 'an element that draws the placeholder').not.toBeNull();
    expect(styleOf(drawn!)).toMatchObject({ overflow: 'hidden', 'text-overflow': 'ellipsis', 'white-space': 'nowrap' });
  });

  // Forced colours repaints the input's transparent placeholder, so the drawn
  // copy has to go or the text is painted twice.
  it('leaves only the input placeholder in forced colours', async () => {
    const { row } = await open();
    const drawn = within(row).getByText('Search operators…');
    expect(styleOf(drawn).display).toBe('block');
    expect(styleOf(drawn, 'forced-colors: active').display).toBe('none');
  });
});

describe('every other control', () => {
  it('keeps the Foundryx focus ring', async () => {
    document.documentElement.setAttribute('data-fx', 'on');
    await openOperatorSearch();
    const button = screen.getByRole('combobox', { name: 'Fact', hidden: true });
    button.setAttribute('data-test-focus', '');
    expect(styleOf(button).outline).toBe('2px solid var(--fx-link)');
  });
});
