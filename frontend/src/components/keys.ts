/**
 * What the keys screen knows about keys: their scopes, their status and why a change failed.
 */

import { ApiError } from '@webbpulse/api-client';

import { explain, hasStatus } from '../api/errors';
import { ScopeSchema, type ApiKey, type Scope } from '../api/schemas';

/** One day, in milliseconds. */
const DAY_MS = 86_400_000;

/** The fewest characters of a key that tell it from another. */
const DISTINCT_PREFIX_LENGTH = 12;

/** What each scope lets a key do, in the order they are offered. */
export const SCOPE_MEANINGS: Readonly<Record<Scope, string>> = {
  'events:write': 'Send events. All a service that records events needs.',
  'events:read': 'Read events and verify the chain.',
  'org:manage': 'Create, rotate and revoke every API key in the account.',
};

/**
 * Names a key in a sentence.
 *
 * @param key - The key.
 * @returns Its name, or its prefix when it has none.
 */
export function keyLabel(key: ApiKey): string {
  return key.name === '' ? key.prefix : key.name;
}

/** What marks a key's creator as a person instead of another key. */
const PERSON_PREFIX = 'user:';

/** What marks a key that Waxtrail issued, such as a tenant's first one. */
const ISSUED_PREFIX = 'svc-';

/**
 * Says who created a key. A rotated key was created by whoever rotated it.
 *
 * @param key - The key.
 * @param keys - The tenant's keys, among which a creating key is found by its id.
 * @param readerId - The id the API knows the reader by.
 * @returns The words that follow "Created", such as `by you`.
 */
export function describeCreator(key: ApiKey, keys: readonly ApiKey[], readerId: string): string {
  const creator = key.created_by ?? '';
  if (creator === '') {
    return 'by an unrecorded creator';
  }
  if (creator.startsWith(PERSON_PREFIX)) {
    return creator === readerId ? 'by you' : `by person ${creator.slice(PERSON_PREFIX.length)}`;
  }
  if (creator.startsWith(ISSUED_PREFIX)) {
    return 'by Waxtrail';
  }
  const minter = keys.find((candidate) => candidate.key_id === creator);
  return `by key ${minter === undefined ? creator : keyLabel(minter)}`;
}

/** Whether a key still works. */
export type KeyStatus = 'active' | 'expired' | 'revoked';

/**
 * Tells whether a key still works.
 *
 * @param key - The key.
 * @param now - The current time, in milliseconds.
 * @returns Its status.
 */
export function keyStatus(key: ApiKey, now: number): KeyStatus {
  if (key.revoked_at !== '') {
    return 'revoked';
  }
  return key.expires_at !== null && Date.parse(key.expires_at) <= now ? 'expired' : 'active';
}

/**
 * Orders keys for reading: working ones first, then the newest first.
 *
 * @param keys - The keys.
 * @param now - The current time, in milliseconds.
 * @returns A sorted copy.
 */
export function sortKeys(keys: readonly ApiKey[], now: number): ApiKey[] {
  const rank = (key: ApiKey): number => (keyStatus(key, now) === 'active' ? 0 : 1);
  return [...keys].sort(
    (a, b) => rank(a) - rank(b) || Date.parse(b.created_at) - Date.parse(a.created_at),
  );
}

/**
 * Finds the key the reader is signed in with, by its visible start.
 *
 * @param keys - The tenant's keys.
 * @param isOwnPrefix - Tells whether a prefix starts the session's key.
 * @param now - The current time, in milliseconds.
 * @returns The key, or null when none or more than one could be it.
 */
export function findOwnKey(
  keys: readonly ApiKey[],
  isOwnPrefix: (prefix: string) => boolean,
  now: number,
): ApiKey | null {
  const matches = keys.filter(
    (key) =>
      key.prefix.length >= DISTINCT_PREFIX_LENGTH &&
      keyStatus(key, now) === 'active' &&
      isOwnPrefix(key.prefix),
  );
  return matches.length === 1 ? (matches[0] ?? null) : null;
}

/**
 * Lists the scopes the reader may give a new key: the ones their own key holds.
 *
 * @param own - The reader's key, or null when it is not known.
 * @returns The scopes. All of them when the reader's key is not known, and the API then decides.
 */
export function grantableScopes(own: ApiKey | null): Scope[] {
  return ScopeSchema.options.filter((scope) => own === null || own.scopes.includes(scope));
}

/**
 * Works out when a key made now stops working.
 *
 * @param days - How many days it lasts, or zero for no end.
 * @param now - The current time, in milliseconds.
 * @returns The instant, or null for never.
 */
export function expiryAfter(days: number, now: number): string | null {
  return days === 0 ? null : new Date(now + days * DAY_MS).toISOString();
}

/**
 * Explains why a change to a key failed.
 *
 * @param error - The error.
 * @param fallback - What to say when no answer came back.
 * @returns The sentence to show.
 */
export function explainKeyChange(error: unknown, fallback: string): string {
  if (hasStatus(error, 404)) {
    return 'This key has already stopped working. Close this and reload the list.';
  }
  if (hasStatus(error, 409)) {
    return 'This key was already rotated. Use its replacement.';
  }
  return error instanceof ApiError && error.status > 0 ? explain(error, fallback) : fallback;
}
