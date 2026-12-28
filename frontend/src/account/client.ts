/**
 * The client behind the console's own accounts, and the note that tells a
 * reload there is an account session to restore.
 */

import { createAuthClient, type AuthClient } from '@webbpulse/auth';

/** Where the note about an account session lives. It holds no part of one. */
export const ACCOUNT_STORAGE_KEY = 'waxtrail.account';

/** The page that creates an account. */
export const SIGN_UP_PATH = '/register';

/** The page that asks for a password reset. */
export const FORGOT_PASSWORD_PATH = '/forgot-password';

/** Which news the sign-in page opens with. */
export type SignInNotice = 'verified' | 'reset';

/** Where the API serves the console's accounts. */
const IDENTITY_PATHS = {
  login: '/v1/identity/login',
  refresh: '/v1/identity/refresh',
  logout: '/v1/identity/logout',
  register: '/v1/identity/register',
  verifyEmail: '/v1/identity/verify-email',
  verifyEmailConfirm: '/v1/identity/verify-email/confirm',
  passwordReset: '/v1/identity/reset',
  passwordResetConfirm: '/v1/identity/reset/confirm',
} as const;

/**
 * Creates the client that signs people in. It holds the access token in memory
 * only; the browser holds the refresh cookie, which no script can read.
 *
 * @param baseUrl - The API's origin.
 * @param fetch - The transport; defaults to the browser's `fetch`.
 * @returns The client.
 */
export function createConsoleAuth(
  baseUrl: string,
  fetch?: typeof globalThis.fetch,
): AuthClient<unknown> {
  return createAuthClient({
    baseUrl,
    paths: IDENTITY_PATHS,
    clientOptions: { credentials: 'same-origin', ...(fetch ? { fetch } : {}) },
  });
}

/**
 * Tells whether an account was signed in here when the page was last open.
 *
 * @returns True when there may be a session to restore.
 */
export function remembersAccount(): boolean {
  try {
    return localStorage.getItem(ACCOUNT_STORAGE_KEY) === 'signed-in';
  } catch {
    return false;
  }
}

/**
 * Notes whether an account is signed in here. Without storage the note is
 * lost, and a reload asks for the password again.
 *
 * @param signedIn - Whether one is.
 */
export function rememberAccount(signedIn: boolean): void {
  try {
    if (signedIn) {
      localStorage.setItem(ACCOUNT_STORAGE_KEY, 'signed-in');
    } else {
      localStorage.removeItem(ACCOUNT_STORAGE_KEY);
    }
  } catch {
    return;
  }
}
