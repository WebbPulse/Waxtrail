/**
 * What the account pages say. None of it tells whether an address has an
 * account, because anyone can type any address.
 */

import { getErrorCode } from '@webbpulse/api-client';

import { explain, hasStatus } from '../api/errors';

/** Shown for every refused sign-in, whatever the reason. */
export const SIGN_IN_REFUSED =
  'Sign-in failed. Check your email and password, and that you have confirmed your address.';

/** Shown after asking for a password reset. */
export const RESET_REQUESTED = 'If that address has an account, a reset link is on its way.';

/** Shown after asking for another confirmation link. */
export const LINK_REQUESTED =
  'If that address has an account to confirm, a new link is on its way.';

/** Shown when the two typed passwords are not the same. */
export const PASSWORDS_DIFFER = 'The two passwords do not match.';

/** Shown when a request got no answer. */
export const UNREACHABLE = 'Waxtrail could not be reached. Try again.';

/** Shown where the API has no account mail to offer. */
const NO_ACCOUNT_MAIL = 'Waxtrail cannot send account email yet.';

/** Refusals of the account routes that the console words itself. */
const REFUSALS: Readonly<Record<string, string>> = {
  REGISTRATION_DISABLED: 'New accounts are not open yet.',
  EMAIL_UNAVAILABLE: 'Email could not be sent right now. Try again in a few minutes.',
};

/**
 * Tells whether the API answered that the address must be confirmed first. It
 * says so for a new address and a taken one alike.
 *
 * @param error - The error.
 * @returns True when it did.
 */
export function needsConfirmation(error: unknown): boolean {
  return getErrorCode(error) === 'EMAIL_VERIFICATION_REQUIRED';
}

/**
 * Explains a failed account request.
 *
 * @param error - The error.
 * @returns The sentence to show.
 */
export function explainAccount(error: unknown): string {
  return REFUSALS[getErrorCode(error) ?? ''] ?? explain(error, UNREACHABLE);
}

/**
 * Explains a failed request for account mail. Where the API sends none, its
 * routes do not exist and the network edge refuses them.
 *
 * @param error - The error.
 * @returns The sentence to show.
 */
export function explainMail(error: unknown): string {
  return hasStatus(error, 401) || hasStatus(error, 404) ? NO_ACCOUNT_MAIL : explainAccount(error);
}
