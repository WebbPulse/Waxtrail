/**
 * What the hash-chain check found for one event. It takes only props, so the
 * console and the embeddable viewer share it.
 */

import { LoadError, Skeleton, SkeletonRegion } from '@webbpulse/ui';

import type { AuditEvent, Verification } from '../api/schemas';
import { formatInstant, formatNumber, shortHash } from './format';

/** Where the check stands. */
export type ChainCheckState =
  | { status: 'checking' }
  | { status: 'failed'; message: string; retry: () => void }
  | { status: 'done'; verification: Verification };

/** Props of {@link ChainCheck}. */
export interface ChainCheckProps {
  /** The event that was checked. */
  event: AuditEvent;
  /** Where the check stands. */
  state: ChainCheckState;
}

/** The previous hash of the first event in a chain. */
const GENESIS_HASH = '0'.repeat(64);

/**
 * Says what the server checked, and what it found.
 *
 * @param event - The event that was checked.
 * @param verification - The server's answer.
 * @returns The sentence.
 */
function finding(event: AuditEvent, verification: Verification): string {
  const broken = verification.broken_link;
  if (broken) {
    return `The Waxtrail server found a problem at event ${formatNumber(broken.seq)}: ${broken.reason}.`;
  }
  if (verification.checked === 0) {
    return 'The Waxtrail server found no stored event to check here.';
  }
  const link =
    event.prev_hash === GENESIS_HASH
      ? 'it is the first in its chain'
      : `so does its link to event ${formatNumber(event.seq - 1)}`;
  return `The Waxtrail server recomputed this event's hash from the stored record. It matches, and ${link}.`;
}

/**
 * Shows the result of the server's check of one event, and the two hashes that
 * hold it in place. Nothing reads as passed until the server has answered that
 * it checked the event.
 *
 * @param props - The event and the state of its check.
 * @returns The result.
 */
export function ChainCheck({ event, state }: ChainCheckProps) {
  if (state.status === 'failed') {
    return (
      <div className="wt-chain" data-result="unchecked">
        <p className="wt-chain-verdict">Not checked</p>
        <LoadError message={state.message} onRetry={state.retry} />
      </div>
    );
  }
  if (state.status === 'checking') {
    return (
      <SkeletonRegion label="Checking this event's hash" className="wt-chain">
        <Skeleton className="wt-skeleton-line" />
        <Skeleton className="wt-skeleton-line" />
      </SkeletonRegion>
    );
  }
  const { verification } = state;
  const broken = verification.broken_link;
  const checkpoint = verification.checkpoint;
  const result = !verification.ok ? 'failed' : verification.checked > 0 ? 'passed' : 'unchecked';
  return (
    <div className="wt-chain" data-result={result}>
      <p className="wt-chain-verdict" role="status">
        <span className="wt-mark" aria-hidden="true" />
        {
          { passed: 'Hash check passed', failed: 'Hash check failed', unchecked: 'Not checked' }[
            result
          ]
        }
      </p>
      <p className="wt-chain-why">{finding(event, verification)}</p>
      <dl className="wt-links">
        <div>
          <dt>Previous hash</dt>
          <dd title={event.prev_hash}>
            {event.prev_hash === GENESIS_HASH ? 'None, start of chain' : shortHash(event.prev_hash)}
          </dd>
        </div>
        <div>
          <dt>Hash</dt>
          <dd title={event.hash}>{shortHash(event.hash)}</dd>
        </div>
        {broken?.expected_hash ? (
          <div>
            <dt>Expected</dt>
            <dd title={broken.expected_hash}>{shortHash(broken.expected_hash)}</dd>
          </div>
        ) : null}
        {broken?.actual_hash ? (
          <div>
            <dt>Found</dt>
            <dd title={broken.actual_hash}>{shortHash(broken.actual_hash)}</dd>
          </div>
        ) : null}
      </dl>
      {checkpoint ? (
        <p className="wt-chain-why">
          {checkpoint.matches ? 'It matches' : 'It does not match'} the checkpoint anchored on{' '}
          {formatInstant(checkpoint.anchored_at)}.
        </p>
      ) : null}
    </div>
  );
}
