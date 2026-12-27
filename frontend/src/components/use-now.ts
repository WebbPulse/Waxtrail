/**
 * The current time, for telling whether a key has expired.
 */

import { useEffect, useState } from 'react';

/** How often the time moves on, in milliseconds. */
const TICK_MS = 30_000;

/**
 * Reads the current time and keeps it moving.
 *
 * @returns The time, in milliseconds.
 */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
    }, TICK_MS);
    return () => {
      clearInterval(timer);
    };
  }, []);
  return now;
}
