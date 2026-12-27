import { describe, expect, it } from 'vitest';

import { toInstant, toTyped } from './filters';

describe('filter times', () => {
  it('reads and writes a typed time in UTC', () => {
    expect(toInstant('2026-01-15T09:00', 'utc')).toBe('2026-01-15T09:00:00.000Z');
    expect(toTyped('2026-01-15T09:00:00.000Z', 'utc')).toBe('2026-01-15T09:00');
  });

  it('returns a local time unchanged after a round trip', () => {
    expect(toTyped(toInstant('2026-07-15T09:00', 'local'), 'local')).toBe('2026-07-15T09:00');
  });

  it('drops a time it cannot read', () => {
    expect(toInstant('soon', 'utc')).toBe('');
    expect(toTyped('soon', 'local')).toBe('');
  });
});
