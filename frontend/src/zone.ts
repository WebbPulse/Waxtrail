/**
 * The reader's choice between local time and UTC, kept across visits.
 */

import { useState } from 'react';

import type { TimeZoneChoice } from './viewer/format';

/** Where the choice is stored. Nothing else about a session ever is. */
export const ZONE_STORAGE_KEY = 'waxtrail.zone';

/**
 * Reads the stored choice.
 *
 * @returns The choice, local time when there is none or storage is blocked.
 */
function storedZone(): TimeZoneChoice {
  try {
    return localStorage.getItem(ZONE_STORAGE_KEY) === 'utc' ? 'utc' : 'local';
  } catch {
    return 'local';
  }
}

/**
 * Holds the reader's time zone choice.
 *
 * @returns The choice and a setter that also stores it.
 */
export function useTimeZoneChoice(): [TimeZoneChoice, (zone: TimeZoneChoice) => void] {
  const [zone, setZone] = useState(storedZone);
  return [
    zone,
    (next) => {
      setZone(next);
      try {
        localStorage.setItem(ZONE_STORAGE_KEY, next);
      } catch {
        return;
      }
    },
  ];
}
