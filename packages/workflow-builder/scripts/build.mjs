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
  // host's bundler resolves from this package's declared dependencies. The
  // shared service client is the one exception: it ships only as a release
  // file, so a host could not install it by name; it is bundled instead.
  packages: 'external',
  plugins: [
    {
      name: 'bundle-shared-service-client',
      setup(b) {
        b.onResolve({ filter: /^@foundryx\/shared-service-client$/ }, () => ({
          path: resolve(pkg, '../shared-service-client/dist/index.js'),
        }));
      },
    },
  ],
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
// The dashboard's own base stylesheet gives the shared components their
// reduced-motion, contrast and focus-ring rules. Its Metronic component and
// demo imports style screens the builder does not have, so they stay out.
const baseCss = readFileSync(join(frontend, 'css/styles.css'), 'utf8')
  .split('\n')
  .filter((line) => !/^@import '\.\/(components|demos)\//.test(line))
  .join('\n');
const entry = [
  baseCss,
  "@import '@xyflow/react/dist/style.css';",
  ...sources.map((f) => `@source '${f}';`),
].join('\n');

const LAYER_ORDER = ['theme', 'base', 'components', 'utilities'];

/** Splits `:root<compound><rest>` into the root's own conditions (attributes,
 * classes, pseudo-classes such as `[data-fx='on'].dark:not(...)`) and the rest. */
function splitRootCompound(s) {
  let i = ':root'.length;
  let depth = 0;
  for (; i < s.length; i++) {
    const c = s[i];
    if (c === '\\') {
      i++;
      continue;
    }
    if (c === '(' || c === '[') depth++;
    else if (c === ')' || c === ']') depth--;
    else if (depth === 0 && /[\s>+~,]/.test(c)) break;
  }
  return { cond: s.slice(':root'.length, i), rest: s.slice(i) };
}

/** `:root[data-fx='on']...` (the Foundryx palette switch and its settings)
 * holds when the builder root itself, or an ancestor such as the host's
 * <html>, carries the conditions. Declaration-only rules stay at zero
 * specificity so a host's `.fx-wfb { --fx-ink: ... }` wins. */
function scopeRootCompound(s) {
  const { cond, rest } = splitRootCompound(s);
  const onRoot = [`.fx-wfb${cond}`, `${cond} .fx-wfb`];
  // `.dark` may sit on the host page while the switch sits on the builder.
  const noDark = cond.replace(/(?<![\w-]|:not\()\.dark(?![\w-])/g, '');
  if (noDark !== cond) onRoot.push(`.dark .fx-wfb${noDark}`);
  const list = onRoot.join(', ');
  if (!rest.trim()) return [`:where(${list})`];
  return [`.fx-wfb:where(${list})${rest}`];
}

function scopeSelector(sel) {
  const s = sel.trim();
  if (/^(:root|:host|html|body|:root, :host)$/.test(s)) return [':where(.fx-wfb)'];
  if (/^:root[[.:]/.test(s) && !s.startsWith(':root,')) return scopeRootCompound(s);
  // Zero specificity, like the light variables, so a host's `.dark .fx-wfb { --primary: ... }` wins.
  if (s === '.dark') return [':where(.fx-wfb.dark)', ':where(.dark .fx-wfb)'];
  if (s.startsWith('.dark ')) {
    const rest = s.slice(6);
    return [`.dark .fx-wfb ${rest}`, `.fx-wfb.dark ${rest}`];
  }
  // `:root` inside an escaped class name (`.\[\:root\[...\]_\&\]`) is part of
  // the class the markup carries; only a real `:root` is the page root.
  return [`.fx-wfb ${s.replace(/(?<!\\):root/g, ':where(.fx-wfb)')}`];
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
