/**
 * Root component of the console: the session and the routes.
 */

import { createApiClient } from '@webbpulse/api-client';
import { clearPolledQueryCache } from '@webbpulse/api-client/react';
import { ToastProvider } from '@webbpulse/ui';
import { useRef, useState } from 'react';
import { Link, Navigate, Route, Routes } from 'react-router-dom';

import { createWaxtrailApi, type WaxtrailApi } from './api/waxtrail';
import { EventsPage } from './components/EventsPage';
import { KeysPage } from './components/KeysPage';
import { Layout } from './components/Layout';
import { OrganizationPage, OrganizationsPage } from './components/OrganizationPages';
import {
  canManageKeys,
  canReadEvents,
  EVENTS_PATH,
  KEYS_PATH,
  REFERENCE_PATH,
} from './components/organizations';
import { SignInPage } from './components/SignInPage';
import { ApiReferencePage } from './reference/ApiReferencePage';
import { SessionContext, type Session } from './session';

/** Props of {@link App}. */
export interface AppProps {
  /** The API's origin. */
  apiBaseUrl: string;
  /** The transport; defaults to the browser's `fetch`. */
  fetch?: typeof globalThis.fetch;
  /** True when `fetch` answers with made-up events. */
  sampleData?: boolean;
}

/**
 * Renders the console. Everything but sign-in and the API
 * reference needs a session, and a session ends when the API stops accepting its key. The caller supplies the router.
 *
 * @param props - The API origin and the transport.
 * @returns The console.
 */
export function App({ apiBaseUrl, fetch, sampleData = false }: AppProps) {
  const [session, setSession] = useState<Session | null>(null);
  const openSessionId = useRef<string | null>(null);

  /** Forgets the key and everything read with it. */
  function signOut(): void {
    openSessionId.current = null;
    clearPolledQueryCache();
    setSession(null);
  }

  /**
   * Ends a session whose key the API refused. A late refusal of an earlier
   * key leaves the session that replaced it open.
   *
   * @param id - The session the refused request belongs to.
   */
  function endRefusedSession(id: string): void {
    if (openSessionId.current === id) {
      signOut();
    }
  }

  /**
   * Reads the key's identity again, unless its session has ended meanwhile.
   *
   * @param id - The session the answer belongs to.
   * @param api - The session's API.
   */
  async function refreshIdentity(id: string, api: WaxtrailApi): Promise<void> {
    const identity = await api.identify();
    setSession((current) => (current?.id === id ? { ...current, identity } : current));
  }

  /**
   * Asks the API who the key is, and starts a session when it answers.
   * Requests carry the console's own cookies, because the staging access gate
   * reads its sign-in from one. The API itself reads only the key.
   *
   * @param apiKey - The key, sent as a bearer token and never stored.
   */
  async function signIn(apiKey: string): Promise<void> {
    const options = {
      baseUrl: apiBaseUrl,
      credentials: 'same-origin' as const,
      getAuthToken: () => apiKey,
      ...(fetch ? { fetch } : {}),
    };
    const identity = await createWaxtrailApi(createApiClient(options)).identify();
    const id = crypto.randomUUID();
    const api = createWaxtrailApi(
      createApiClient({
        ...options,
        onUnauthorized: () => {
          endRefusedSession(id);
        },
      }),
    );
    openSessionId.current = id;
    setSession({
      id,
      identity,
      api,
      refreshIdentity: () => refreshIdentity(id, api),
      isOwnPrefix: (prefix) => apiKey.startsWith(prefix),
      signOut,
    });
  }

  return (
    <SessionContext value={session}>
      <ToastProvider>
        <Routes>
          <Route element={<Layout sampleData={sampleData} />}>
            <Route path={REFERENCE_PATH} element={<ApiReferencePage />} />
            {session ? (
              <>
                <Route
                  index
                  element={
                    <Navigate
                      to={
                        canManageKeys(session.identity) && !canReadEvents(session.identity)
                          ? KEYS_PATH
                          : EVENTS_PATH
                      }
                      replace
                    />
                  }
                />
                <Route path="events" element={<OrganizationsPage />} />
                <Route path="organizations/:organizationId" element={<OrganizationPage />}>
                  <Route path="events" element={<EventsPage />} />
                </Route>
                <Route path="keys" element={<KeysPage />} />
                <Route
                  path="*"
                  element={
                    <p className="wt-missing">
                      Page not found. <Link to={EVENTS_PATH}>Go to events</Link>
                    </p>
                  }
                />
              </>
            ) : (
              <Route path="*" element={<SignInPage onSignIn={signIn} />} />
            )}
          </Route>
        </Routes>
      </ToastProvider>
    </SessionContext>
  );
}
