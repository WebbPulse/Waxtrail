/**
 * What the API's refusals mean to a reader.
 */

import { ApiError, errorMessage } from '@webbpulse/api-client';

/** Statuses whose meaning the console explains better than the API's own detail. */
const MEANINGS: Readonly<Record<number, string>> = {
  401: 'Your sign-in is no longer accepted. Sign in again.',
  409: 'An event here failed its integrity check, so it cannot be shown. Verify the whole chain to find where it breaks.',
  429: 'Too many requests. Wait a moment, then try again.',
};

/** What the network edge says when it refuses a request before the API sees it. */
const EDGE_REFUSAL = 'Forbidden';

/**
 * Tells whether an error is the API's answer with a given status.
 *
 * @param error - The error.
 * @param status - The HTTP status.
 * @returns True when it is.
 */
export function hasStatus(error: unknown, status: number): boolean {
  return error instanceof ApiError && error.status === status;
}

/**
 * Explains a failed request. A 403 keeps the API's detail, which tells a
 * missing scope from a shredded tenant, unless it never reached the API.
 *
 * @param error - The error.
 * @param fallback - What to say when the error explains nothing.
 * @returns The sentence to show.
 */
export function explain(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    const meaning = MEANINGS[error.status];
    if (meaning) {
      return meaning;
    }
    if (error.status === 403 && errorMessage(error, EDGE_REFUSAL) === EDGE_REFUSAL) {
      return 'This request was refused before it reached Waxtrail. Reload the page, then try again.';
    }
    if (error.status >= 500) {
      return 'Waxtrail had a problem answering. Try again.';
    }
  }
  return errorMessage(error, fallback);
}
