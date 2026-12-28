/**
 * What the hash check found for one event. It takes only props, so the console
 * and the embeddable viewer share it.
 */

import { Button, LoadError } from '@webbpulse/ui';

import type { AuditEvent, Verification } from '../api/schemas';
import { formatInstant, formatNumber, type TimeZoneChoice } from './format';
import { GENESIS_HASH } from './hash';
import { HashComparison } from './HashComparison';
import { HashValue } from './HashValue';
import { Mark, type CheckResult } from './Mark';
import { Seal, type SealState } from './Seal';

/** Where the check stands. */
export type ChainCheckState =
  | { status: 'idle' }
  | { status: 'checking' }
  | { status: 'failed'; message: string }
  | {
      status: 'done';
      /** The hash the browser computed from the record on screen. */
      recomputed: string;
      /** The server's check of the event in its chain. */
      verification: Verification;
    };

/** Props of {@link ChainCheck}. */
export interface ChainCheckProps {
  /** The event to check. */
  event: AuditEvent;
  /** Where the check stands. */
  state: ChainCheckState;
  /** Runs the check. */
  onCheck: () => void;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
}

/** What a person should do when an event fails its check. */
export const FAILED_NEXT_STEP =
  'Do not rely on this event or the ones after it. Copy the full record and compare it with your own logs.';

/** The result as a person reads it. */
interface Finding {
  result: CheckResult;
  why: string;
}

/**
 * Judges the two checks together. It passes only when the browser's hash and
 * the server's both agree with the recorded one.
 *
 * @param event - The event that was checked.
 * @param recomputed - The hash the browser computed.
 * @param verification - The server's answer.
 * @returns The result and what it rests on.
 */
function judge(event: AuditEvent, recomputed: string, verification: Verification): Finding {
  const broken = verification.broken_link;
  if (recomputed !== event.hash) {
    return {
      result: 'failed',
      why: `Your browser recomputed this event's hash from the record shown here, and it does not match the recorded hash.`,
    };
  }
  if (broken) {
    return {
      result: 'failed',
      why: `The Waxtrail server found a problem at event ${formatNumber(broken.seq)}: ${broken.reason}.`,
    };
  }
  if (!verification.ok) {
    return { result: 'failed', why: 'The Waxtrail server reported that the chain does not hold.' };
  }
  if (verification.checked === 0) {
    return { result: 'unchecked', why: 'The Waxtrail server found no stored event to check here.' };
  }
  const link =
    event.prev_hash === GENESIS_HASH
      ? 'that it is the first in its chain'
      : `its link to event ${formatNumber(event.seq - 1)}`;
  return {
    result: 'passed',
    why: `Your browser recomputed this event's hash from the record shown here, and it matches. The Waxtrail server confirmed ${link}.`,
  };
}

/** The seal each result shows. Only a passed check presses it in wax. */
const SEALS: Record<CheckResult, SealState> = {
  passed: 'pressed',
  failed: 'cracked',
  unchecked: 'sketched',
};

const TITLES: Record<CheckResult, string> = {
  passed: 'Hash check passed',
  failed: 'Hash check failed',
  unchecked: 'Could not check',
};

/** Props of {@link Outcome}. */
interface OutcomeProps extends Finding {
  /** The server's answer. */
  verification: Verification;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
}

/**
 * Says what a finished check found.
 *
 * @param props - The finding and what it rests on.
 * @returns The outcome.
 */
function Outcome({ result, why, verification, zone }: OutcomeProps) {
  const { checkpoint } = verification;
  return (
    <>
      <p className="wt-chain-verdict">
        <Mark result={result} />
        {TITLES[result]}
      </p>
      <p className="wt-chain-why">{why}</p>
      {result === 'failed' ? <p>{FAILED_NEXT_STEP}</p> : null}
      {checkpoint ? (
        <p className="wt-chain-why">
          {checkpoint.matches ? 'It matches' : 'It does not match'} the checkpoint anchored on{' '}
          {formatInstant(checkpoint.anchored_at, zone)}.
        </p>
      ) : null}
    </>
  );
}

/**
 * Shows the event's seal, a button that checks it, what the check found and the
 * two hashes that hold the event in place. The seal is only a sketch until a
 * check has passed, so nothing reads as passed before then. A screen reader is
 * told all of the result except the hashes, which are too long to listen to.
 *
 * @param props - The event and the state of its check.
 * @returns The section's content.
 */
export function ChainCheck({ event, state, onCheck, zone }: ChainCheckProps) {
  const finding =
    state.status === 'done' ? judge(event, state.recomputed, state.verification) : null;
  return (
    <div
      className="wt-chain"
      data-result={finding?.result ?? (state.status === 'failed' ? 'unchecked' : state.status)}
    >
      <div className="wt-impression">
        <Seal hash={event.hash} size={136} state={SEALS[finding?.result ?? 'unchecked']} />
        <div className="wt-impression-text">
          <div className="wt-chain-result" role="status">
            {state.status === 'idle' ? <p className="wt-chain-why">Not checked yet.</p> : null}
            {state.status === 'checking' ? (
              <p className="wt-visually-hidden">Checking this event.</p>
            ) : null}
            {state.status === 'failed' ? (
              <p className="wt-chain-verdict">
                <Mark result="unchecked" />
                {TITLES.unchecked}
              </p>
            ) : null}
            {finding && state.status === 'done' ? (
              <Outcome {...finding} verification={state.verification} zone={zone} />
            ) : null}
          </div>
          {state.status === 'failed' ? (
            <LoadError message={state.message} onRetry={onCheck} />
          ) : null}
          {finding?.result === 'failed' && state.status === 'done' ? (
            <HashComparison
              expected={state.verification.broken_link?.expected_hash ?? state.recomputed}
              found={state.verification.broken_link?.actual_hash ?? event.hash}
            />
          ) : null}
          {state.status === 'idle' || state.status === 'checking' ? (
            <Button
              className="wt-check"
              variant="outline"
              size="sm"
              loading={state.status === 'checking'}
              onClick={onCheck}
            >
              Check this event
            </Button>
          ) : null}
        </div>
      </div>
      <dl className="wt-links">
        <div>
          <dt>Hash</dt>
          <dd>
            <HashValue hash={event.hash} subject="the hash" />
          </dd>
        </div>
        <div>
          <dt>Previous hash</dt>
          <dd>
            {event.prev_hash === GENESIS_HASH ? (
              'None, start of chain'
            ) : (
              <HashValue hash={event.prev_hash} subject="the previous hash" />
            )}
          </dd>
        </div>
      </dl>
    </div>
  );
}
