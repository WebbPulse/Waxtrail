/**
 * Recomputes an event's hash in the browser, the way the Waxtrail API does:
 * SHA-256 over the previous hash and the RFC 8785 canonical JSON of the record.
 */

import type { AuditEvent } from '../api/schemas';

/** The previous hash of the first event in a chain. */
export const GENESIS_HASH = '0'.repeat(64);

/** The fields a hash covers. It must match `HASHED_FIELDS` in the API's `chain.py`. */
const HASHED_FIELDS = [
  'schema_version',
  'tenant_id',
  'organization_id',
  'seq',
  'id',
  'idempotency_key',
  'occurred_at',
  'received_at',
  'action',
  'actor',
  'target',
  'context',
  'payload',
  'before',
  'after',
  'outcome',
  'dry_run',
  'reason',
] as const;

/** A record with the hash before it: all a hash is computed from. */
export type HashableEvent = Pick<AuditEvent, 'prev_hash'> & Readonly<Record<string, unknown>>;

/**
 * Writes a JSON value in RFC 8785 canonical form: keys sorted by UTF-16 code
 * unit, no spaces, and numbers and strings as ECMAScript writes them.
 *
 * @param value - The value, as parsed from JSON.
 * @returns The canonical text.
 */
export function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(canonicalJson).join(',')}]`;
  }
  if (typeof value === 'object' && value !== null) {
    const fields = Object.entries(value)
      .filter(([, field]) => field !== undefined)
      .sort(([left], [right]) => (left < right ? -1 : 1))
      .map(([name, field]) => `${JSON.stringify(name)}:${canonicalJson(field)}`);
    return `{${fields.join(',')}}`;
  }
  return JSON.stringify(value);
}

/**
 * Computes the hash an event should carry.
 *
 * @param event - The event, with every field the API returned.
 * @returns The hash, as 64 lower-case hexadecimal digits.
 * @throws Error When the browser offers no Web Crypto, as on an insecure page.
 */
export async function computeHash(event: HashableEvent): Promise<string> {
  const fields: Record<string, unknown> = { ...event };
  const hashed = Object.fromEntries(
    HASHED_FIELDS.filter((name) => (fields[name] ?? null) !== null).map((name) => [
      name,
      fields[name],
    ]),
  );
  const previous = Uint8Array.from(event.prev_hash.match(/../g) ?? [], (pair) =>
    Number.parseInt(pair, 16),
  );
  const record = new TextEncoder().encode(canonicalJson(hashed));
  const input = new Uint8Array(previous.length + record.length);
  input.set(previous);
  input.set(record, previous.length);
  const digest = await crypto.subtle.digest('SHA-256', input);
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
}
