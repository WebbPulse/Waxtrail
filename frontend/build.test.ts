// @vitest-environment node

import { afterEach, describe, expect, it, vi } from 'vitest';
import { build } from 'vite';

/** Text that only the sample events carry. */
const SAMPLE_MARKERS = ['org_northwind', 'Lindqvist', 'sample-api'];

/**
 * Builds the console in memory.
 *
 * @param mode - The Vite mode to build in.
 * @returns Every emitted script's name and code, joined.
 */
async function builtCode(mode: string): Promise<string> {
  const result = await build({ mode, logLevel: 'silent', build: { write: false } });
  const outputs = Array.isArray(result) ? result : [result];
  return outputs
    .flatMap((bundle) => ('output' in bundle ? bundle.output : []))
    .map((file) => (file.type === 'chunk' ? `${file.fileName}\n${file.code}` : file.fileName))
    .join('\n');
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('the built console', () => {
  it.each([
    ['production', 'production'],
    ['staging', 'production'],
    ['fixtures', 'production'],
    ['fixtures', 'development'],
  ])(
    'carries no sample events in %s mode with NODE_ENV=%s',
    async (mode, nodeEnv) => {
      vi.stubEnv('NODE_ENV', nodeEnv);
      vi.stubEnv('VITE_SAMPLE_DATA', 'true');
      const code = await builtCode(mode);
      expect(code).toContain('/v1/events');
      for (const marker of SAMPLE_MARKERS) {
        expect(code).not.toContain(marker);
      }
    },
    60_000,
  );
});
