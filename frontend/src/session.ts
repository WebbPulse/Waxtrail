/**
 * The signed-in session: one API key and one organization, held in memory only.
 */

import { createContext, useContext } from 'react';

import type { WaxtrailApi } from './api/waxtrail';

/** What a person typed to sign in. */
export interface Credentials {
  /** The API key, sent as a bearer token and never stored. */
  apiKey: string;
  /** The organization whose events are read. */
  organizationId: string;
}

/** A signed-in session. */
export interface Session {
  /** Tells one sign-in from the next, so nothing cached crosses between keys. */
  id: string;
  /** The organization whose events are read. */
  organizationId: string;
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
