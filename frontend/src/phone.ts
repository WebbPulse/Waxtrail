/**
 * Whether the window is phone width, where panels open as full-screen sheets.
 */

import { useSyncExternalStore } from 'react';

/** The media query for a phone. `styles.css` uses the same width. */
export const PHONE_QUERY = '(width < 40rem)';

/** The media query for an open event replacing the list. `styles.css` uses the same width. */
export const ONE_PANE_QUERY = '(width < 64rem)';

/**
 * Listens for the window crossing the phone width.
 *
 * @param onChange - Called each time it does.
 * @returns The function that stops listening.
 */
function subscribe(onChange: () => void): () => void {
  const query = window.matchMedia(PHONE_QUERY);
  query.addEventListener('change', onChange);
  return () => {
    query.removeEventListener('change', onChange);
  };
}

/**
 * Reads the width now.
 *
 * @returns True on a phone.
 */
function isPhoneWidth(): boolean {
  return window.matchMedia(PHONE_QUERY).matches;
}

/**
 * Follows whether the window is phone width.
 *
 * @returns True on a phone.
 */
export function usePhoneWidth(): boolean {
  return useSyncExternalStore(subscribe, isPhoneWidth);
}
