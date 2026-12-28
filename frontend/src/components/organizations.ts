/**
 * Which organization the console shows: its addresses, and what the key may do.
 */

import type { Identity } from '../api/waxtrail';
import { readFilters, writeFilters } from './filters';

/** The page that opens the only organization, or offers a choice of several. */
export const EVENTS_PATH = '/events';

/** The page for the account's keys, which belong to no one organization. */
export const KEYS_PATH = '/keys';

/** The public page about every route of the API. */
export const REFERENCE_PATH = '/reference';

/** The organization the API records changes to the account's keys in. */
export const ACCOUNT_ORGANIZATION = 'waxtrail';

/** The addresses that name an organization. */
export const ORGANIZATION_PATTERN = '/organizations/:organizationId/*';

/** The search parameter naming the open event by its sequence. */
export const EVENT_PARAM = 'event';

/**
 * Builds the address of an organization's events.
 *
 * @param organizationId - The organization.
 * @returns The path.
 */
export function eventsPath(organizationId: string): string {
  return `/organizations/${encodeURIComponent(organizationId)}/events`;
}

/**
 * Keeps the search parameters that mean the same in another organization. An
 * actor, a target's ID and an event's number belong to the one being left.
 *
 * @param params - The address's search parameters.
 * @returns The parameters to open the other organization with.
 */
export function carryFilters(params: URLSearchParams): URLSearchParams {
  return writeFilters({ ...readFilters(params), actor: '', target_id: '' });
}

/**
 * Lists the organizations the account has sent events to. The one the API
 * writes itself says nothing about whether the account has started.
 *
 * @param identity - Who the key is.
 * @returns The organizations.
 */
export function recordedOrganizations(identity: Identity): string[] {
  return identity.organizations.filter((id) => id !== ACCOUNT_ORGANIZATION);
}

/**
 * Tells whether a key may read events.
 *
 * @param identity - Who the key is.
 * @returns True when it holds `events:read`.
 */
export function canReadEvents(identity: Identity): boolean {
  return identity.scopes.includes('events:read');
}

/**
 * Tells whether a key may manage the account's keys.
 *
 * @param identity - Who the key is.
 * @returns True when it holds `org:manage`.
 */
export function canManageKeys(identity: Identity): boolean {
  return identity.scopes.includes('org:manage');
}

/**
 * Tells whether a key can change anything, which browsing never needs.
 *
 * @param identity - Who the key is.
 * @returns True when it can send events or manage keys.
 */
export function canChangeData(identity: Identity): boolean {
  return identity.scopes.some((scope) => scope !== 'events:read');
}
