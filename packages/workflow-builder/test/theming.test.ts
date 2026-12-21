// Theming contract: a host restyles the builder through CSS variables only.
// - The Foundryx palette (`data-fx="on"`) works below the builder root.
// - Every `--fx-*` default has zero specificity, so a host's own
//   `.fx-wfb { --fx-ink: var(--my-ink); }` wins whatever the load order.
// - Branch lines read `--fx-branch-*`, defaulting to the colours they had.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { describe, expect, it } from 'vitest';

const pkgDir = join(dirname(fileURLToPath(import.meta.url)), '..');
const css = readFileSync(join(pkgDir, 'dist/styles.css'), 'utf8');
const js = readFileSync(join(pkgDir, 'dist/index.js'), 'utf8');
const root = postcss.parse(css);

type Decl = { selector: string; prop: string; value: string; order: number };

/** Every custom-property declaration outside keyframes and media queries. */
function customDecls(): Decl[] {
  const out: Decl[] = [];
  let order = 0;
  root.walkRules((rule) => {
    let p = rule.parent;
    while (p && p.type !== 'root') {
      if (p.type === 'atrule') return;
      p = p.parent;
    }
    rule.walkDecls(/^--/, (d) => {
      for (const selector of rule.selectors) out.push({ selector, prop: d.prop, value: d.value, order: order++ });
    });
  });
  return out;
}
const decls = customDecls();

/** The value the cascade gives `prop` on `el`, for zero-specificity rules (last match wins). */
function valueOn(el: Element, prop: string): string | undefined {
  const hits = decls.filter((d) => d.prop === prop && safeMatches(el, d.selector));
  return hits.length ? hits[hits.length - 1].value : undefined;
}
function safeMatches(el: Element, selector: string): boolean {
  try {
    return el.matches(selector);
  } catch {
    return false;
  }
}

/** True when the whole selector is one `:where(...)`, i.e. specificity 0. */
function zeroSpecificity(selector: string): boolean {
  if (!selector.startsWith(':where(')) return false;
  let depth = 0;
  for (let i = 6; i < selector.length; i++) {
    const c = selector[i];
    if (c === '\\') {
      i++;
      continue;
    }
    if (c === '(') depth++;
    if (c === ')') {
      depth--;
      if (depth === 0) return i === selector.length - 1;
    }
  }
  return false;
}

function mount(html: string): Element {
  document.body.innerHTML = html;
  return document.querySelector('.fx-wfb')!;
}

describe('Foundryx palette switch (data-fx) inside the package', () => {
  it('applies the palette when the builder root carries data-fx="on"', () => {
    const el = mount('<div class="fx-wfb" data-fx="on"></div>');
    expect(valueOn(el, '--fx-ink')).toBe('oklch(0.28 0.03 260)');
    expect(valueOn(el, '--fx-act')).toBe('#cc3333');
    expect(valueOn(el, '--fx-r-pill')).toBe('999px');
  });

  it('applies the palette when the host page carries data-fx="on" on an ancestor', () => {
    const el = mount('<div data-fx="on"><div class="fx-wfb"></div></div>');
    expect(valueOn(el, '--fx-ink')).toBe('oklch(0.28 0.03 260)');
  });

  it('picks the chosen light and dark palettes', () => {
    const sand = mount('<div class="fx-wfb" data-fx="on" data-fx-pal="sand"></div>');
    expect(valueOn(sand, '--fx-bg')).toBe('oklch(0.962 0.009 84.6)');
    const midnight = mount('<div class="fx-wfb dark" data-fx="on"></div>');
    expect(valueOn(midnight, '--fx-bg')).toBe('oklch(0.183 0.031 263.4)');
    const hostDark = mount('<div class="dark"><div class="fx-wfb" data-fx="on" data-fx-dpal="forest"></div></div>');
    expect(valueOn(hostDark, '--fx-bg')).toBe('oklch(0.185 0.016 173.8)');
  });

  it('leaves the palette off without the switch', () => {
    const el = mount('<div class="fx-wfb"></div>');
    expect(valueOn(el, '--fx-ink')).toBeUndefined();
  });

  it('never rewrites :root inside an escaped utility class name', () => {
    expect(css).not.toContain('\\:where(.fx-wfb)');
  });
});

describe('host token map', () => {
  it('declares every --fx-* default at zero specificity, so a host .fx-wfb rule wins', () => {
    const fx = decls.filter((d) => d.prop.startsWith('--fx-'));
    expect(fx.length).toBeGreaterThan(40);
    expect(fx.filter((d) => !zeroSpecificity(d.selector)).map((d) => `${d.selector} { ${d.prop} }`)).toEqual([]);
  });
});

describe('branch line colours', () => {
  const OLD: Record<string, string> = {
    true: '#16a34a',
    false: '#dc2626',
    answer: '#2563eb',
    timeout: '#d97706',
    inside: '#16a34a',
    outside: '#64748b',
  };
  it.each(Object.entries(OLD))('%s branch line reads its variable, defaulting to %s', (port, hex) => {
    expect(js).toContain(`var(--fx-branch-${port}, ${hex})`);
  });
});
