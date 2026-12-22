import { resolve } from 'node:path';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

// Snapshots and date assertions are recorded in UTC (the CI runner's zone).
// Pin it here, before any worker starts, so a run on a machine in another
// zone (UTC+8 here) renders the same dates instead of failing on them.
process.env.TZ = 'UTC';

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      // tsconfig maps `@/*` to both `./*` and `./app/components/*`; a vite alias is
      // a single prefix replace, so name the app/components-only prefix first.
      '@foundryx/lead-capture': resolve(__dirname, '../packages/lead-capture/src'),
      '@/partials': resolve(__dirname, 'app/components/partials'),
      '@': resolve(__dirname, '.'),
    },
    // The lead capture source sits outside this folder; its imports resolve here.
    dedupe: [
      'react',
      'react-dom',
      'lucide-react',
      '@tanstack/react-table',
      '@testing-library/react',
      '@testing-library/user-event',
      'next',
      'next-auth',
    ],
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./vitest.setup.ts'],
    include: ['**/*.{test,spec}.?(c|m)[jt]s?(x)', '../packages/lead-capture/src/**/*.test.{ts,tsx}'],
    exclude: ['node_modules/**', '.next/**'],
  },
});
