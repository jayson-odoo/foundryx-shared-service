// Builds dist/index.js (ESM, packages external), dist/styles.css and
// dist/index.d.ts from the dashboard's own source in service_frontend: the
// package is the same files, never a copy of them.
import { build } from 'esbuild';
import { copyFileSync, mkdirSync, rmSync, writeFileSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildPackageCss } from '../../../scripts/package-css.mjs';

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
const css = await buildPackageCss({ root: ROOT, sources, extraImports: ["@import '@xyflow/react/dist/style.css';"] });
writeFileSync(join(dist, 'styles.css'), css);

// ---- Types ---------------------------------------------------------------
copyFileSync(join(pkg, 'types/index.d.ts'), join(dist, 'index.d.ts'));
console.log(`built ${sources.length} source files, ${(readFileSync(join(dist, 'index.js')).length / 1024).toFixed(0)} KB js`);
