/**
 * Opens and ends the console's session, for an account or an API key.
 */

import { createApiClient } from '@webbpulse/api-client';
import { clearPolledQueryCache } from '@webbpulse/api-client/react';
import type { AuthClient } from '@webbpulse/auth';
import { useCallback, useEffect, useRef, useState } from 'react';

import { createConsoleAuth, rememberAccount, remembersAccount } from './account/client';
import { UNREACHABLE } from './account/messages';
import { explain } from './api/errors';
import { createWaxtrailApi, type WaxtrailApi } from './api/waxtrail';
import type { Session } from './session';

/** What stands between a reader and the console while no session is open. */
export type Closed =
  | { kind: 'signed-out'; ended: boolean }
  | { kind: 'restoring' }
  | { kind: 'unopened'; message: string };

/** The console's session and what opens and ends it. */
export interface ConsoleSession {
  /** The client the account pages use. */
  auth: AuthClient<unknown>;
  /** The open session, or null. */
  session: Session | null;
  /** Why no session is open. */
  closed: Closed;
  /** Opens a session with an API key; rejects when the API refuses it. */
  signInWithKey: (apiKey: string) => Promise<void>;
  /** Opens the account the auth client is signed in to. */
  openAccount: (email?: string) => Promise<void>;
  /** Tries again to restore and open the account. */
  retryAccount: () => void;
  /** Signs the account out. */
  leaveAccount: () => void;
}

/** What is open, kept outside React so a late answer can be told from a current one. */
interface OpenSession {
  /** The session's id. */
  id: string;
  /** True when it belongs to an account rather than an API key. */
  account: boolean;
}

/**
 * Holds the console's session. Requests carry the console's own cookies,
 * because the staging access gate reads its sign-in from one. The API reads
 * only the bearer token, except for the account's refresh cookie.
 *
 * @param baseUrl - The API's origin.
 * @param fetch - The transport; defaults to the browser's `fetch`.
 * @returns The session and its handlers.
 */
export function useConsoleSession(
  baseUrl: string,
  fetch?: typeof globalThis.fetch,
): ConsoleSession {
  const [auth] = useState(() => createConsoleAuth(baseUrl, fetch));
  const [session, setSession] = useState<Session | null>(null);
  const [closed, setClosed] = useState<Closed>(() =>
    remembersAccount() ? { kind: 'restoring' } : { kind: 'signed-out', ended: false },
  );
  const open = useRef<OpenSession | null>(null);
  const settling = useRef(false);

  /** Forgets the session and everything read with it. */
  const close = useCallback((ended: boolean): void => {
    rememberAccount(false);
    open.current = null;
    clearPolledQueryCache();
    setSession(null);
    setClosed({ kind: 'signed-out', ended });
  }, []);

  /** Signs the account out, here at once and at the API when it answers. */
  const leaveAccount = useCallback((): void => {
    close(false);
    void auth.logout().catch(() => undefined);
  }, [auth, close]);

  /** Shows a session the API has identified. */
  const show = useCallback((shown: Omit<Session, 'refreshIdentity'>): void => {
    open.current = { id: shown.id, account: shown.account !== null };
    setSession({
      ...shown,
      refreshIdentity: async () => {
        const identity = await shown.api.identify();
        setSession((current) => (current?.id === shown.id ? { ...current, identity } : current));
      },
    });
  }, []);

  const signInWithKey = useCallback(
    async (apiKey: string): Promise<void> => {
      const id = crypto.randomUUID();
      const api: WaxtrailApi = createWaxtrailApi(
        createApiClient({
          baseUrl,
          credentials: 'same-origin',
          getAuthToken: () => apiKey,
          ...(fetch ? { fetch } : {}),
          onUnauthorized: () => {
            if (open.current?.id === id) {
              close(false);
            }
          },
        }),
      );
      show({
        id,
        account: null,
        identity: await api.identify(),
        api,
        isOwnPrefix: (prefix) => apiKey.startsWith(prefix),
        signOut: () => {
          close(false);
        },
      });
    },
    [baseUrl, close, fetch, show],
  );

  const openAccount = useCallback(
    async (email?: string): Promise<void> => {
      rememberAccount(true);
      const id = crypto.randomUUID();
      const api: WaxtrailApi = createWaxtrailApi(
        createApiClient({
          baseUrl,
          credentials: 'same-origin',
          auth,
          ...(fetch ? { fetch } : {}),
        }),
      );
      try {
        show({
          id,
          account: { email: email ?? null },
          identity: await api.identify(),
          api,
          isOwnPrefix: () => false,
          signOut: leaveAccount,
        });
      } catch (error) {
        setClosed({ kind: 'unopened', message: explain(error, UNREACHABLE) });
      }
    },
    [auth, baseUrl, fetch, leaveAccount, show],
  );

  /** Opens the restored account, or says why there is none. */
  const settleAccount = useCallback(async (): Promise<void> => {
    if (settling.current) {
      return;
    }
    settling.current = true;
    if (auth.getAccessToken() !== null) {
      await openAccount();
    } else {
      const { error } = auth.getState();
      if (error === null) {
        close(true);
      } else {
        setClosed({ kind: 'unopened', message: explain(error.cause, UNREACHABLE) });
      }
    }
    settling.current = false;
  }, [auth, close, openAccount]);

  useEffect(
    () =>
      auth.subscribe((state) => {
        if (state.status === 'anonymous' && open.current?.account === true) {
          close(state.sessionEnded?.reason !== 'logged-out');
        }
      }),
    [auth, close],
  );

  useEffect(() => {
    if (remembersAccount()) {
      void auth.initialize().then(settleAccount);
    }
  }, [auth, settleAccount]);

  return {
    auth,
    session,
    closed,
    signInWithKey,
    openAccount,
    retryAccount: () => {
      setClosed({ kind: 'restoring' });
      void auth.initialize().then(settleAccount);
    },
    leaveAccount,
  };
}
