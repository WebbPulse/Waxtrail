import { createApiClient } from '@webbpulse/api-client';
import { describe, expect, it } from 'vitest';

import { explain } from './errors';
import { createWaxtrailApi } from './waxtrail';

/**
 * Lists events against an API that fails, and explains the failure.
 *
 * @param answer - What the transport does.
 * @returns The sentence shown.
 */
async function explained(answer: () => Promise<Response>): Promise<string> {
  const api = createWaxtrailApi(createApiClient({ baseUrl: 'http://api.test', fetch: answer }));
  const failure: unknown = await api.listEvents('org', {}).catch((error: unknown) => error);
  return explain(failure, 'Fallback.');
}

describe('explaining a failure', () => {
  it.each([
    [401, 'Invalid API key.', /no longer accepted/],
    [403, 'This key lacks events:read.', /^This key lacks events:read\.$/],
    [403, 'This tenant was shredded.', /^This tenant was shredded\.$/],
    [403, 'Forbidden', /refused before it reached Waxtrail/],
    [409, 'Integrity.', /failed its integrity check/],
    [429, 'Slow down.', /Too many requests/],
    [500, 'Internal Server Error', /had a problem answering/],
  ])('explains a %i (%s)', async (status, detail, expected) => {
    expect(await explained(() => Promise.resolve(Response.json({ detail }, { status })))).toMatch(
      expected,
    );
  });

  it('says something when the server cannot be reached', async () => {
    expect(await explained(() => Promise.reject(new TypeError('Failed to fetch')))).not.toBe('');
  });
});
