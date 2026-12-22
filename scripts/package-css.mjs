// The one stylesheet recipe of the screen packages under packages/: the
// dashboard's base rules plus Tailwind's scan of the bundled files, every rule
// scoped below the package's root class.
import postcss from 'postcss';
import tailwind from '@tailwindcss/postcss';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), '../service_frontend');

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
 * holds when the package root itself, or an ancestor such as the host's
 * <html>, carries the conditions. Declaration-only rules stay at zero
 * specificity so a host's own `<root> { --fx-ink: ... }` wins. */
function scopeRootCompound(s, root) {
  const { cond, rest } = splitRootCompound(s);
  const onRoot = [`${root}${cond}`, `${cond} ${root}`];
  // `.dark` may sit on the host page while the switch sits on the package root.
  const noDark = cond.replace(/(?<![\w-]|:not\()\.dark(?![\w-])/g, '');
  if (noDark !== cond) onRoot.push(`.dark ${root}${noDark}`);
  const list = onRoot.join(', ');
  if (!rest.trim()) return [`:where(${list})`];
  return [`${root}:where(${list})${rest}`];
}

function scopeSelector(sel, root) {
  const s = sel.trim();
  if (/^(:root|:host|html|body|:root, :host)$/.test(s)) return [`:where(${root})`];
  if (/^:root[[.:]/.test(s) && !s.startsWith(':root,')) return scopeRootCompound(s, root);
  // Zero specificity, like the light variables, so a host's `.dark <root> { --primary: ... }` wins.
  if (s === '.dark') return [`:where(${root}.dark)`, `:where(.dark ${root})`];
  if (s.startsWith('.dark ')) {
    const rest = s.slice(6);
    return [`.dark ${root} ${rest}`, `${root}.dark ${rest}`];
  }
  // `:root` inside an escaped class name (`.\[\:root\[...\]_\&\]`) is part of
  // the class the markup carries; only a real `:root` is the page root.
  return [`${root} ${s.replace(/(?<!\\):root/g, `:where(${root})`)}`];
}

/** Keeps every rule below the package's root and flattens cascade layers so
 * the host's unlayered CSS cannot outrank the package's utilities. */
function scopePlugin(scope) {
  return {
    postcssPlugin: 'scope-to-package-root',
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
        rule.selectors = rule.selectors.flatMap((sel) => scopeSelector(sel, scope));
      });
    },
  };
}
scopePlugin.postcss = true;

/** `root`: the package's root class (`.fx-wfb`); `sources`: absolute paths of
 * the bundled files; `extraImports`: more `@import` lines. */
export async function buildPackageCss({ root, sources, extraImports = [] }) {
  // The dashboard's own base stylesheet gives the shared components their
  // reduced-motion, contrast and focus-ring rules. Its Metronic component and
  // demo imports style screens the packages do not have, so they stay out.
  const baseCss = readFileSync(join(frontend, 'css/styles.css'), 'utf8')
    .split('\n')
    .filter((line) => !/^@import '\.\/(components|demos)\//.test(line))
    .join('\n');
  const entry = [baseCss, ...extraImports, ...sources.map((f) => `@source '${f}';`)].join('\n');
  const result = await postcss([tailwind({ base: frontend }), scopePlugin(root)]).process(entry, {
    from: join(frontend, 'css/_builder-entry.css'),
  });
  return result.css;
}
