// Builds dist/index.js (ESM, packages external), dist/styles.css and
// dist/index.d.ts from the dashboard's own source in service_frontend: the
// package is the same files, never a copy of them.
import { build } from 'esbuild';
import postcss from 'postcss';
import tailwind from '@tailwindcss/postcss';
import { copyFileSync, mkdirSync, rmSync, writeFileSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const pkg = resolve(here, '..');
const frontend = resolve(pkg, '../../service_frontend');
const dist = join(pkg, 'dist');
export const ROOT = '.fx-wfb';

rmSync(dist, { recursive: true, force: true });
mkdirSync(dist, { recursive: true });

// ---- JavaScript ----------------------------------------------------------
const result = await build({
  entryPoints: [join(pkg, 'src/index.ts')],
  outfile: join(dist, 'index.js'),
  bundle: true,
  format: 'esm',
  platform: 'browser',
  target: 'es2020',
  jsx: 'automatic',
  alias: { '@': frontend },
  // Every bare import (react, radix-ui, @xyflow/react ...) stays an import the
  // host's bundler resolves from this package's declared dependencies.
  packages: 'external',
  define: { 'process.env.NODE_ENV': '"production"' },
  banner: { js: '"use client";' },
  metafile: true,
  logLevel: 'warning',
});
writeFileSync(join(dist, 'metafile.json'), JSON.stringify(result.metafile));

// ---- Stylesheet ----------------------------------------------------------
const sources = Object.keys(result.metafile.inputs)
  .filter((f) => /\.(tsx?|ts)$/.test(f))
  .map((f) => resolve(pkg, f));
const entry = [
  "@import 'tailwindcss';",
  `@import '${frontend}/css/config.reui.css';`,
  `@import '${frontend}/css/foundryx-tokens.css';`,
  "@import '@xyflow/react/dist/style.css';",
  '@custom-variant dark (&:is(.dark *));',
  '@custom-variant light (&:not(.dark *));',
  '@layer base { * { @apply border-border; } }',
  ...sources.map((f) => `@source '${f}';`),
].join('\n');

const LAYER_ORDER = ['theme', 'base', 'components', 'utilities'];

function scopeSelector(sel) {
  const s = sel.trim();
  if (/^(:root|:host|html|body|:root, :host)$/.test(s)) return [':where(.fx-wfb)'];
  if (s === '.dark') return ['.fx-wfb.dark', '.dark .fx-wfb'];
  if (s.startsWith('.dark ')) {
    const rest = s.slice(6);
    return [`.dark .fx-wfb ${rest}`, `.fx-wfb.dark ${rest}`];
  }
  return [`.fx-wfb ${s.replaceAll(':root', ':where(.fx-wfb)')}`];
}

/** Keeps every rule below the builder's root and flattens cascade layers so
 * the host's unlayered CSS cannot outrank the builder's utilities. */
function scopePlugin() {
  return {
    postcssPlugin: 'scope-to-builder-root',
    Once(root) {
      const top = [...root.nodes];
      const layered = [];
      const rest = [];
      for (const node of top) {
        if (node.type === 'atrule' && node.name === 'layer') {
          if (node.nodes) layered.push(node);
          node.remove();
        } else rest.push(node);
      }
      const rank = (n) => {
        const i = LAYER_ORDER.indexOf(n.params.trim());
        return i === -1 ? LAYER_ORDER.length : i;
      };
      layered.sort((a, b) => rank(a) - rank(b));
      const imports = rest.filter((n) => n.type === 'atrule' && ['import', 'charset'].includes(n.name));
      const others = rest.filter((n) => !imports.includes(n));
      root.removeAll();
      for (const n of [...imports, ...layered.flatMap((l) => l.nodes), ...others]) root.append(n);
      // Layers can nest (properties inside utilities); unwrap the rest.
      root.walkAtRules('layer', (at) => {
        if (at.nodes) at.replaceWith(at.nodes);
        else at.remove();
      });
      root.walkRules((rule) => {
        let p = rule.parent;
        while (p && p.type !== 'root') {
          if (p.type === 'atrule' && /keyframes$/.test(p.name)) return;
          p = p.parent;
        }
        rule.selectors = rule.selectors.flatMap(scopeSelector);
      });
    },
  };
}
scopePlugin.postcss = true;

const css = await postcss([tailwind({ base: frontend }), scopePlugin()]).process(entry, {
  from: join(frontend, 'css/_builder-entry.css'),
});
writeFileSync(join(dist, 'styles.css'), css.css);

// ---- Types ---------------------------------------------------------------
copyFileSync(join(pkg, 'types/index.d.ts'), join(dist, 'index.d.ts'));
console.log(`built ${sources.length} source files, ${(readFileSync(join(dist, 'index.js')).length / 1024).toFixed(0)} KB js`);
