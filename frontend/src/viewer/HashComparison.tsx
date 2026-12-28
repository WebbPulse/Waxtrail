/**
 * Two hashes laid out so that the digit where they part is easy to see.
 */

import { CopyButton } from '@webbpulse/ui';

import { firstDifference } from './hash-difference';

const LINE_LENGTH = 32;

/** Props of {@link Digits}. */
interface DigitsProps {
  /** The hash in hexadecimal. */
  hash: string;
  /** Where it parts from the other hash, or null when it does not. */
  difference: number | null;
}

/**
 * Writes a whole hash in lines of 32 digits, marking the one where it parts
 * from the other hash.
 *
 * @param props - The hash and where it differs.
 * @returns The digits.
 */
function Digits({ hash, difference }: DigitsProps) {
  const starts = Array.from(
    { length: Math.ceil(hash.length / LINE_LENGTH) },
    (_, line) => line * LINE_LENGTH,
  );
  return (
    <code>
      {starts.map((start) => {
        const line = hash.slice(start, start + LINE_LENGTH);
        const at = difference === null ? line.length : Math.max(difference - start, 0);
        const marked = difference !== null && difference >= start ? line.charAt(at) : '';
        return (
          <span key={start}>
            {line.slice(0, at)}
            {marked ? <mark>{marked}</mark> : null}
            <b>{line.slice(at + marked.length)}</b>
          </span>
        );
      })}
    </code>
  );
}

/** Props of {@link HashComparison}. */
export interface HashComparisonProps {
  /** The hash the record should have. */
  expected: string;
  /** The hash that was found. */
  found: string;
}

/**
 * Shows two hashes in full, one above the other with their digits lined up, and
 * says where they first differ.
 *
 * @param props - The two hashes.
 * @returns The comparison.
 */
export function HashComparison({ expected, found }: HashComparisonProps) {
  const difference = firstDifference(expected, found);
  return (
    <div className="wt-compare">
      <dl>
        <div>
          <dt>Expected hash</dt>
          <dd>
            <Digits hash={expected} difference={difference} />
            <CopyButton value={expected} subject="the expected hash" />
          </dd>
        </div>
        <div>
          <dt>Found hash</dt>
          <dd>
            <Digits hash={found} difference={difference} />
            <CopyButton value={found} subject="the found hash" />
          </dd>
        </div>
      </dl>
      {difference === null ? null : (
        <p className="wt-chain-why">They first differ at digit {difference + 1}.</p>
      )}
    </div>
  );
}
