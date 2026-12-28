/**
 * Checks an organization's proof for a day in the browser, and says what was found.
 */

import type { AuditEvent, DayProof } from '../api/schemas';
import { formatNumber } from '../viewer/format';
import { computeHash } from '../viewer/hash';
import type { CheckResult } from '../viewer/Mark';
import { computeRoot } from '../viewer/merkle';

/** An event as it is recorded now: null when it is gone, `damaged` when the API's own check refuses it. */
export type AnchoredEvent = AuditEvent | 'damaged' | null;

/** What a finished check found. */
export interface DayFinding {
  /** Whether the day's proof holds. */
  result: CheckResult;
  /** What the result rests on. */
  why: string;
}

/** Writes a UTC day. */
const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: 'long', timeZone: 'UTC' });

/**
 * Writes a UTC day as a person reads it.
 *
 * @param day - The day, as `YYYY-MM-DD`.
 * @returns The day.
 */
export function describeDay(day: string): string {
  return DAY.format(new Date(day));
}

/**
 * Finds the newest day that can have a root: the last one to have ended in UTC.
 *
 * @param now - The time now, in milliseconds.
 * @returns The day, as `YYYY-MM-DD`.
 */
export function lastEndedDay(now: number): string {
  return new Date(now - 86_400_000).toISOString().slice(0, 10);
}

/**
 * Says where a day's signed root is stored.
 *
 * @param day - The day, as `YYYY-MM-DD`.
 * @returns The object's key in the checkpoint store.
 */
export function rootLocation(day: string): string {
  return `roots/${day}/root.json`;
}

/**
 * Checks a day's proof. It passes only when the proof is for this organization
 * and day, its path leads to the day's root, and the event it anchors still has
 * the anchored hash when the browser recomputes it.
 *
 * @param organizationId - The organization the proof should be for.
 * @param day - The day it should be for, as `YYYY-MM-DD`.
 * @param answer - The proof and the day's root.
 * @param event - The event the proof anchors, as it is recorded now.
 * @returns What the check found.
 */
export async function checkDayProof(
  organizationId: string,
  day: string,
  { proof, statement }: DayProof,
  event: AnchoredEvent,
): Promise<DayFinding> {
  const { leaf } = proof;
  if (leaf.organization_id !== organizationId || proof.date !== day || statement.date !== day) {
    return {
      result: 'failed',
      why: 'Waxtrail answered with a proof for another organization or day.',
    };
  }
  if (
    proof.tree_size !== statement.tree_size ||
    (await computeRoot(proof)) !== statement.root_hash
  ) {
    return {
      result: 'failed',
      why: `Recomputed in your browser: the proof does not lead to the root stored for ${describeDay(day)}.`,
    };
  }
  const anchored = formatNumber(leaf.seq);
  if (event === null) {
    return {
      result: 'failed',
      why: `The root anchors event ${anchored}, but Waxtrail no longer has that event.`,
    };
  }
  if (event === 'damaged') {
    return {
      result: 'failed',
      why: `The root anchors event ${anchored}, but the Waxtrail server says that event no longer matches its own hash.`,
    };
  }
  if (event.seq !== leaf.seq || (await computeHash(event)) !== leaf.hash) {
    return {
      result: 'failed',
      why: `Recomputed in your browser: event ${anchored} does not match the hash anchored on ${describeDay(day)}.`,
    };
  }
  return {
    result: 'passed',
    why: `Recomputed in your browser: event ${anchored} still has the hash anchored on ${describeDay(day)}, and that hash is included in the day's root.`,
  };
}
