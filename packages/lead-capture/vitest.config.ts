import { defineConfig } from 'vitest/config';

// Tests import the built dist only: they prove the package as a host installs
// it, with no alias into the dashboard source and no Next.js around.
export default defineConfig({
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./test/setup.ts'],
    include: ['test/**/*.test.{ts,tsx}'],
  },
});
