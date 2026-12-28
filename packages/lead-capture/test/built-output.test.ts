import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { describe, expect, it } from 'vitest';

const pkgDir = join(dirname(fileURLToPath(import.meta.url)), '..');
const pkg = JSON.parse(readFileSync(join(pkgDir, 'package.json'), 'utf8'));
const js = readFileSync(join(pkgDir, 'dist/index.js'), 'utf8');
const css = readFileSync(join(pkgDir, 'dist/styles.css'), 'utf8');

function importedSpecifiers(source: string): string[] {
  const found = new Set<string>();
  for (const m of source.matchAll(/(?:^|\n)\s*(?:import|export)\s[^'"\n]*?from\s*["']([^"']+)["']|(?:^|\n)\s*import\s*["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)/g)) {
    found.add(m[1] ?? m[2] ?? m[3]);
  }
  return [...found];
}

function packageName(spec: string): string {
  const parts = spec.split('/');
  return spec.startsWith('@') ? parts.slice(0, 2).join('/') : parts[0];
}

describe('built JavaScript', () => {
  const specs = importedSpecifiers(js);

  it('reads the specifiers it imports', () => {
    expect(specs.length).toBeGreaterThan(5);
  });

  it('imports nothing from next, next-auth or the dashboard source (package goal: host-free)', () => {
    const bad = specs.filter((s) => /^next($|\/|-)/.test(s) || s.startsWith('@/') || s.startsWith('.'));
    expect(bad).toEqual([]);
  });

  it('declares every package it imports; react and react-dom are peers only', () => {
    const declared = new Set([...Object.keys(pkg.dependencies), ...Object.keys(pkg.peerDependencies)]);
    const missing = [...new Set(specs.map(packageName))].filter((n) => !declared.has(n));
    expect(missing).toEqual([]);
    expect(Object.keys(pkg.dependencies)).not.toContain('react');
    expect(Object.keys(pkg.dependencies)).not.toContain('react-dom');
    expect(Object.keys(pkg.peerDependencies).sort()).toEqual(['react', 'react-dom']);
  });
});

describe('what the bundle carries', () => {
  it('holds no key, no environment value and no address of ours', () => {
    expect(js).not.toMatch(/process\.env|NEXT_PUBLIC_|fxl_live_|fxk_|sk-[A-Za-z0-9]{8}|client_secret|refresh_token/);
    const hosts = [...js.matchAll(/https?:\/\/([\w.-]+)/g)].map((m) => m[1]);
    expect([...new Set(hosts)].filter((h) => !['www.w3.org', 'hooks.example.com'].includes(h))).toEqual([]);
  });

  it('holds none of the dashboard: its session, its client, its menu', () => {
    const meta = JSON.parse(readFileSync(join(pkgDir, 'dist/metafile.json'), 'utf8'));
    const [output] = Object.values(meta.outputs) as Array<{ inputs: Record<string, { bytesInOutput: number }> }>;
    const files = Object.entries(output.inputs).filter(([, i]) => i.bytesInOutput > 0).map(([f]) => f);
    expect(files.filter((f) => /service_frontend\/(services|config|app)\/|api-client|impersonation|embed-/.test(f))).toEqual([]);
  });
});

describe('built stylesheet', () => {
  const root = postcss.parse(css);
  const selectors: string[] = [];
  root.walkRules((rule) => {
    let p = rule.parent;
    while (p && p.type !== 'root') {
      if (p.type === 'atrule' && /keyframes$/.test((p as postcss.AtRule).name)) return;
      p = p.parent;
    }
    selectors.push(...rule.selectors);
  });

  it('has rules', () => {
    expect(selectors.length).toBeGreaterThan(200);
  });

  it('puts every rule below the package root so the host page is neither reset nor restyled', () => {
    const outside = selectors.filter(
      (s) => !(s.startsWith('.fx-lcp') || s.startsWith(':where(.fx-lcp') || s.startsWith(':where(.dark .fx-lcp')),
    );
    expect(outside).toEqual([]);
  });

  it('has no cascade layers, which would let the host outrank the package', () => {
    let layers = 0;
    root.walkAtRules('layer', () => {
      layers++;
    });
    expect(layers).toBe(0);
  });

  it('declares colour variables at zero specificity so a host override wins', () => {
    const decls: string[] = [];
    root.walkRules(':where(.fx-lcp)', (rule) => {
      rule.walkDecls(/^--(primary|background|foreground|border)$/, (d) => {
        decls.push(d.prop);
      });
    });
    expect(decls).toEqual(expect.arrayContaining(['--primary', '--background', '--foreground', '--border']));
  });

  it('declares the dark colour variables at zero specificity too, so a host override wins in dark mode', () => {
    const dark = selectors.filter((s) => s.startsWith(':where(.dark .fx-lcp)') || s.startsWith(':where(.fx-lcp.dark)'));
    expect(dark).toEqual(expect.arrayContaining([':where(.dark .fx-lcp)', ':where(.fx-lcp.dark)']));
    expect(selectors.filter((s) => /^\.fx-lcp\.dark$|^\.dark \.fx-lcp$/.test(s))).toEqual([]);
  });

  it('keeps the dashboard base rules for reduced motion and focus rings', () => {
    let reducedMotion = 0;
    root.walkAtRules('media', (m) => {
      if (m.params.includes('prefers-reduced-motion')) reducedMotion++;
    });
    expect(reducedMotion).toBeGreaterThan(0);
    expect(selectors).toContain('.fx-lcp *:focus-visible');
  });
});
