/**
 * Root component of the console: the session and the routes.
 */

import { RESET_PASSWORD_PATH, VERIFY_EMAIL_PATH } from '@webbpulse/auth';
import { AuthProvider } from '@webbpulse/auth/react';
import { ToastProvider } from '@webbpulse/ui';
import { Link, Navigate, Route, Routes } from 'react-router-dom';

import { FORGOT_PASSWORD_PATH, SIGN_UP_PATH } from './account/client';
import { ForgotPasswordPage, ResetPasswordPage } from './account/PasswordPages';
import { SignUpPage } from './account/SignUpPage';
import { UnopenedPage } from './account/UnopenedPage';
import { VerifyEmailPage } from './account/VerifyEmailPage';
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
import { PRIVACY_PATH, TERMS_PATH } from './legal/facts';
import { PrivacyPage } from './legal/PrivacyPage';
import { TermsPage } from './legal/TermsPage';
import { ApiReferencePage } from './reference/ApiReferencePage';
import { SessionContext } from './session';
import { useConsoleSession } from './useConsoleSession';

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
 * Renders the console. Everything but the account pages, the legal pages and the
 * API reference needs a session, and a session ends when the API stops accepting its key or
 * its account. The caller supplies the router.
 *
 * @param props - The API origin and the transport.
 * @returns The console.
 */
export function App({ apiBaseUrl, fetch, sampleData = false }: AppProps) {
  const { auth, session, closed, signInWithKey, openAccount, retryAccount, leaveAccount } =
    useConsoleSession(apiBaseUrl, fetch);

  return (
    <AuthProvider client={auth} initializeOnMount={false}>
      <SessionContext value={session}>
        <ToastProvider>
          <Routes>
            <Route element={<Layout sampleData={sampleData} />}>
              <Route path={REFERENCE_PATH} element={<ApiReferencePage />} />
              <Route path={TERMS_PATH} element={<TermsPage />} />
              <Route path={PRIVACY_PATH} element={<PrivacyPage />} />
              <Route path={VERIFY_EMAIL_PATH} element={<VerifyEmailPage />} />
              <Route path={RESET_PASSWORD_PATH} element={<ResetPasswordPage />} />
              {session ? (
                <>
                  {[SIGN_UP_PATH, FORGOT_PASSWORD_PATH].map((path) => (
                    <Route key={path} path={path} element={<Navigate to="/" replace />} />
                  ))}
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
                <>
                  <Route path={SIGN_UP_PATH} element={<SignUpPage onSignedIn={openAccount} />} />
                  <Route path={FORGOT_PASSWORD_PATH} element={<ForgotPasswordPage />} />
                  <Route
                    path="*"
                    element={
                      closed.kind === 'restoring' ? (
                        <p className="wt-missing" role="status">
                          Opening your account…
                        </p>
                      ) : closed.kind === 'unopened' ? (
                        <UnopenedPage
                          message={closed.message}
                          onRetry={retryAccount}
                          onSignOut={leaveAccount}
                        />
                      ) : (
                        <SignInPage
                          ended={closed.ended}
                          onKey={signInWithKey}
                          onSignedIn={openAccount}
                        />
                      )
                    }
                  />
                </>
              )}
            </Route>
          </Routes>
        </ToastProvider>
      </SessionContext>
    </AuthProvider>
  );
}
