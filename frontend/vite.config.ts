/**
 * Vite and Vitest configuration for the Waxtrail console.
 */

import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

export default defineConfig(({ command, mode }) => ({
  plugins: [react()],
  define: { __SAMPLE_DATA__: JSON.stringify(command === 'serve' && mode === 'fixtures') },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}', 'build.test.ts'],
    setupFiles: ['src/testing/setup.ts'],
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
    },
  },
}));
