/**
 * The signed-in session: one API key and what it can read, held in memory only.
 */

import { createContext, useContext } from 'react';

import type { Identity, WaxtrailApi } from './api/waxtrail';

/** A signed-in session. */
export interface Session {
  /** Tells one sign-in from the next, so nothing cached crosses between keys. */
  id: string;
  /** Who the key is and what it can read. */
  identity: Identity;
  /** Reads the identity again, for an organization that is newer than the sign-in. */
  refreshIdentity: () => Promise<void>;
  /** The API, carrying the session's key. */
  api: WaxtrailApi;
  /** Tells whether a listed key's visible prefix starts the session's own key. */
  isOwnPrefix: (prefix: string) => boolean;
  /** Forgets the key. */
  signOut: () => void;
}

/** The session the pages read through. */
export const SessionContext = createContext<Session | null>(null);

/**
 * Returns the session provided above the caller.
 *
 * @returns The session.
 * @throws Error When nobody is signed in.
 */
export function useSession(): Session {
  const session = useContext(SessionContext);
  if (session === null) {
    throw new Error('useSession needs a signed-in session above it.');
  }
  return session;
}

/** The organization whose events the pages below read. */
export const OrganizationContext = createContext<string | null>(null);

/**
 * Returns the organization provided above the caller.
 *
 * @returns The organization's id.
 * @throws Error When no organization is open.
 */
export function useOrganizationId(): string {
  const organizationId = useContext(OrganizationContext);
  if (organizationId === null) {
    throw new Error('useOrganizationId needs an open organization above it.');
  }
  return organizationId;
}
