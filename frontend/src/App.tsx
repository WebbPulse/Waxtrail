/**
 * Root component of the console: the session and the routes.
 */

import { createApiClient } from '@webbpulse/api-client';
import { clearPolledQueryCache } from '@webbpulse/api-client/react';
import { useState } from 'react';
import { Link, Navigate, Route, Routes } from 'react-router-dom';

import { hasStatus } from './api/errors';
import { createWaxtrailApi } from './api/waxtrail';
import { EventsPage } from './components/EventsPage';
import { KeysPage } from './components/KeysPage';
import { Layout } from './components/Layout';
import { SignInPage } from './components/SignInPage';
import { SessionContext, type Credentials, type Session } from './session';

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
 * Renders the console. Everything but sign-in needs a session, and a session
 * ends when the API stops accepting its key. The caller supplies the router.
 *
 * @param props - The API origin and the transport.
 * @returns The console.
 */
export function App({ apiBaseUrl, fetch, sampleData = false }: AppProps) {
  const [session, setSession] = useState<Session | null>(null);

  /** Forgets the key and everything read with it. */
  function signOut(): void {
    clearPolledQueryCache();
    setSession(null);
  }

  /**
   * Tries the credentials and starts a session when the API accepts the key.
   * A 409 still opens one: the key is good, and the reader needs the chain check.
   * Requests carry the console's own cookies, because the staging access gate
   * reads its sign-in from one. The API itself reads only the key.
   *
   * @param credentials - The key and the organization.
   */
  async function signIn({ apiKey, organizationId }: Credentials): Promise<void> {
    const options = {
      baseUrl: apiBaseUrl,
      credentials: 'same-origin' as const,
      getAuthToken: () => apiKey,
      ...(fetch ? { fetch } : {}),
    };
    try {
      await createWaxtrailApi(createApiClient(options)).listEvents(organizationId, {});
    } catch (error) {
      if (!hasStatus(error, 409)) {
        throw error;
      }
    }
    const api = createWaxtrailApi(createApiClient({ ...options, onUnauthorized: signOut }));
    setSession({
      id: crypto.randomUUID(),
      organizationId,
      api,
      isOwnPrefix: (prefix) => apiKey.startsWith(prefix),
      signOut,
    });
  }

  return (
    <SessionContext value={session}>
      <Routes>
        <Route element={<Layout sampleData={sampleData} />}>
          {session ? (
            <>
              <Route index element={<Navigate to="/events" replace />} />
              <Route path="events" element={<EventsPage />} />
              <Route path="keys" element={<KeysPage />} />
              <Route
                path="*"
                element={
                  <p className="wt-missing">
                    Page not found. <Link to="/events">Go to events</Link>
                  </p>
                }
              />
            </>
          ) : (
            <Route path="*" element={<SignInPage onSignIn={signIn} />} />
          )}
        </Route>
      </Routes>
    </SessionContext>
  );
}
