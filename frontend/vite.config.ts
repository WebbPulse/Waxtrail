/**
 * Vite and Vitest configuration for the Waxtrail console.
 */

import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

export default defineConfig(({ command, mode }) => ({
  plugins: [react()],
  define: { __SAMPLE_DATA__: JSON.stringify(command === 'serve' && mode === 'fixtures') },
  build: { assetsInlineLimit: 0 },
  preview: { proxy: { '/v1': 'http://127.0.0.1:8000' } },
  test: {
    projects: [
      {
        extends: true,
        test: {
          name: 'console',
          environment: 'jsdom',
          include: ['src/**/*.test.{ts,tsx}'],
          setupFiles: ['src/testing/setup.ts'],
        },
      },
      {
        extends: true,
        test: { name: 'build', environment: 'node', include: ['*.test.ts'] },
      },
    ],
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
    },
  },
}));
