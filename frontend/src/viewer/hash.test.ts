import { describe, expect, it } from 'vitest';

import { AuditEventSchema } from '../api/schemas';
import { computeHash } from './hash';

/** An answer of the API's own event response, hashed by the backend's `chain.link`. */
const ANSWER = String.raw`{"schema_version": 1, "tenant_id": "01MAX0000000000000000TENANT", "organization_id": "org_northwind", "seq": 1, "id": "01MAX000000000000000000001", "idempotency_key": "k-1", "occurred_at": "2026-12-27T08:00:00.000000Z", "received_at": "2026-12-27T08:00:01.000000Z", "action": "issue.updated", "actor": {"id": "user_1", "kind": "user", "name": "Tom\u00e1s \ud83d\udd12"}, "context": {"\ufb33": 1, "\ud83d\ude00": 2, "a": "line\nbreak \"q\""}, "payload": {"amount": 1.5, "tiny": 1e-07, "big": 1e+21, "none": null, "list": [1, null, true]}, "outcome": "succeeded", "dry_run": false, "prev_hash": "0000000000000000000000000000000000000000000000000000000000000000", "hash": "73fa46f8f5654ecc1280b0b450d677ec016c168552140d62be51fac37863a56a"}`;

describe('recomputing a hash', () => {
  it('agrees with the API on key order, numbers, nulls and non-ASCII text', async () => {
    const event = AuditEventSchema.parse(JSON.parse(ANSWER));
    expect(await computeHash(event)).toBe(event.hash);
  });

  it('disagrees once any recorded field changes', async () => {
    const event = AuditEventSchema.parse(JSON.parse(ANSWER));
    expect(await computeHash({ ...event, action: 'issue.deleted' })).not.toBe(event.hash);
    expect(await computeHash({ ...event, idempotency_key: 'k-2' })).not.toBe(event.hash);
    expect(await computeHash({ ...event, prev_hash: 'f'.repeat(64) })).not.toBe(event.hash);
  });
});
