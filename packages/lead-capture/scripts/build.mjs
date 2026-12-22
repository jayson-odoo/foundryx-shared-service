// Builds dist/index.js (ESM, packages external), dist/styles.css and
// dist/index.d.ts. The screens live in src/; the shared pieces they use are
// bundled from service_frontend, never copied.
import { build } from 'esbuild';
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildPackageCss } from '../../../scripts/package-css.mjs';
import { SEAMS } from './seams.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const pkg = resolve(here, '..');
const frontend = resolve(pkg, '../../service_frontend');
const host = join(pkg, 'src/host');
const dist = join(pkg, 'dist');

rmSync(dist, { recursive: true, force: true });
mkdirSync(dist, { recursive: true });

const seams = {
  name: 'host-stand-ins',
  setup(b) {
    b.onResolve({ filter: /^(@\/|next)/ }, ({ path }) =>
      Object.hasOwn(SEAMS, path) ? { path: join(host, SEAMS[path]) } : undefined,
    );
    b.onResolve({ filter: /^\.\/shell$/ }, ({ importer }) =>
      importer === join(pkg, 'src/context.tsx') ? { path: join(host, 'shell.tsx') } : undefined,
    );
    // It ships only as a release file, so a host could not install it by name.
    b.onResolve({ filter: /^@foundryx\/shared-service-client$/ }, () => ({
      path: resolve(pkg, '../shared-service-client/dist/index.js'),
    }));
    // Bundled, so the screens' notices never appear in the host's own toaster
    // (they share one module-level queue otherwise), nor the host's in theirs.
    b.onResolve({ filter: /^sonner$/ }, () => ({ path: fileURLToPath(import.meta.resolve('sonner')) }));
  },
};

const result = await build({
  entryPoints: [join(pkg, 'src/index.ts')],
  outfile: join(dist, 'index.js'),
  bundle: true,
  format: 'esm',
  platform: 'browser',
  target: 'es2020',
  jsx: 'automatic',
  alias: { '@': frontend },
  // Every other bare import stays an import of a declared dependency.
  packages: 'external',
  plugins: [seams],
  define: { 'process.env.NODE_ENV': '"production"' },
  banner: { js: '"use client";' },
  metafile: true,
  logLevel: 'warning',
});
writeFileSync(join(dist, 'metafile.json'), JSON.stringify(result.metafile));

const sources = Object.keys(result.metafile.inputs)
  .filter((f) => /\.tsx?$/.test(f))
  .map((f) => resolve(pkg, f));
writeFileSync(join(dist, 'styles.css'), await buildPackageCss({ root: '.fx-lcp', sources }));
copyFileSync(join(pkg, 'types/index.d.ts'), join(dist, 'index.d.ts'));
console.log(`built ${sources.length} source files, ${(readFileSync(join(dist, 'index.js')).length / 1024).toFixed(0)} KB js`);
