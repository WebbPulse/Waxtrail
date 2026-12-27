/**
 * What a recorded check of the whole chain says to a reader.
 */

import type { CheckRun } from '../api/schemas';
import { formatInstant, formatNumber, type TimeZoneChoice } from '../viewer/format';
import type { CheckResult } from '../viewer/Mark';

/** A recorded check in words. */
export interface CheckDescription {
  /** What it proved. Anything short of a finished pass is not `passed`. */
  result: CheckResult;
  /** The result in a word or two. */
  title: string;
  /** When it ended, or when it started if it never did. */
  when: string;
  /** Which events it covered and what it found. */
  finding: string;
}

/**
 * Describes a recorded check. It counts as passed only when the server said so
 * and covered every event up to where the check ended.
 *
 * @param run - The check.
 * @param zone - The zone times are written in.
 * @returns The description.
 */
export function describeCheck(run: CheckRun, zone: TimeZoneChoice): CheckDescription {
  const { status, checkpoint, broken_link: broken } = run;
  if (status === 'failed' || broken || checkpoint?.matches === false) {
    return {
      result: 'failed',
      title: 'Failed',
      when: formatInstant(run.updated_at, zone),
      finding: broken
        ? `It failed at event ${formatNumber(broken.seq)}: ${broken.reason}.`
        : checkpoint?.matches === false
          ? `It failed: the events do not match the checkpoint anchored at event ${formatNumber(checkpoint.seq)}.`
          : 'It failed. The server did not say where.',
    };
  }
  const range = `events 1 to ${formatNumber(run.to_seq)}`;
  if (status === 'unfinished' || run.checked !== run.to_seq) {
    return {
      result: 'unchecked',
      title: 'Not finished',
      when: formatInstant(run.started_at, zone),
      finding:
        run.to_seq === 0
          ? 'It did not finish, and covered no events.'
          : `It did not finish. It covered ${range} of ${formatNumber(run.head_seq)}.`,
    };
  }
  return {
    result: 'passed',
    title: 'Passed',
    when: formatInstant(run.updated_at, zone),
    finding: checkpoint
      ? `It passed for ${range} and matched the checkpoint anchored at event ${formatNumber(checkpoint.seq)}.`
      : `It passed for ${range}, with no anchored checkpoint to compare.`,
  };
}
