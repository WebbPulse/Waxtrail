/**
 * Checks, in the browser, that a day's Merkle root includes the organization's chain.
 */

import { Button, Dialog, Field, Input, LoadError } from '@webbpulse/ui';
import { useEffect, useRef, useState, type FormEvent } from 'react';

import { explain, hasStatus } from '../api/errors';
import type { DayProof } from '../api/schemas';
import { useOrganizationId, useSession } from '../session';
import { formatInstant, type TimeZoneChoice } from '../viewer/format';
import { HashValue } from '../viewer/HashValue';
import { Mark, type CheckResult } from '../viewer/Mark';
import {
  checkDayProof,
  describeDay,
  lastEndedDay,
  rootLocation,
  type AnchoredEvent,
  type DayFinding,
} from './day-proof';

/** Where the check stands. */
type DayCheck =
  | { status: 'idle' }
  | { status: 'checking' }
  | { status: 'absent'; day: string }
  | { status: 'stopped'; message: string }
  | { status: 'done'; day: string; finding: DayFinding; answer: DayProof };

const TITLES: Record<CheckResult, string> = {
  passed: 'Daily proof passed',
  failed: 'Daily proof failed',
  unchecked: 'Could not check',
};

/** Props of {@link DayProofDialog}. */
export interface DayProofDialogProps {
  /** The zone times are written in. */
  zone: TimeZoneChoice;
  /** Called when the reader closes the dialog. */
  onClose: () => void;
}

/**
 * Lets a person pick a UTC day and check the organization's proof for it.
 * Nothing reads as passed before a check has run, and picking another day
 * clears the last result.
 *
 * @param props - The zone and the handler.
 * @returns The dialog.
 */
export function DayProofDialog({ zone, onClose }: DayProofDialogProps) {
  const { api } = useSession();
  const organizationId = useOrganizationId();
  const [newest] = useState(() => lastEndedDay(Date.now()));
  const [day, setDay] = useState(newest);
  const [check, setCheck] = useState<DayCheck>({ status: 'idle' });
  const running = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      running.current?.abort();
    },
    [],
  );

  /**
   * Reads the event a day anchors. The API refuses with a 409 when the stored
   * event fails its integrity check, which is a finding rather than an error.
   *
   * @param seq - The event's sequence.
   * @param signal - Aborts the request.
   * @returns The event, null when it is gone, or `damaged`.
   */
  async function readAnchored(seq: number, signal: AbortSignal): Promise<AnchoredEvent> {
    try {
      return await api.readEvent(organizationId, seq, signal);
    } catch (error) {
      if (hasStatus(error, 409)) {
        return 'damaged';
      }
      throw error;
    }
  }

  /** Reads the chosen day's proof and the event it anchors, then checks both. */
  async function run(): Promise<void> {
    running.current?.abort();
    const controller = new AbortController();
    const { signal } = controller;
    running.current = controller;
    setCheck({ status: 'checking' });
    try {
      const answer = await api.readDayProof(organizationId, day, signal);
      if (answer === null) {
        setCheck({ status: 'absent', day });
        return;
      }
      const event = await readAnchored(answer.proof.leaf.seq, signal);
      const finding = await checkDayProof(organizationId, day, answer, event);
      if (!signal.aborted) {
        setCheck({ status: 'done', day, finding, answer });
      }
    } catch (error) {
      if (!signal.aborted) {
        setCheck({
          status: 'stopped',
          message: explain(error, 'The proof could not be read or checked.'),
        });
      }
    }
  }

  const finding = check.status === 'done' ? check.finding : null;
  const result = finding?.result ?? 'unchecked';
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
      title="Daily proof"
      description="Once a day, Waxtrail combines the newest anchored event of every organization into one signed root. This checks that the root includes yours."
    >
      <form
        className="wt-day-form"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          void run();
        }}
      >
        <Field label="Day (UTC)">
          {(control) => (
            <Input
              {...control}
              type="date"
              required
              max={newest}
              value={day}
              onChange={(event) => {
                running.current?.abort();
                setCheck({ status: 'idle' });
                setDay(event.target.value);
              }}
            />
          )}
        </Field>
        <Button type="submit" variant="outline" loading={check.status === 'checking'}>
          Check this day
        </Button>
      </form>
      <div className="wt-chain wt-day-proof" data-result={result}>
        <div className="wt-chain-result" role="status">
          {check.status === 'idle' ? <p className="wt-chain-why">Not checked yet.</p> : null}
          {check.status === 'checking' ? <p className="wt-chain-why">Checking this day.</p> : null}
          {check.status === 'absent' ? (
            <>
              <p className="wt-chain-verdict">
                <Mark result="unchecked" />
                No root to check
              </p>
              <p className="wt-chain-why">
                No signed root for {describeDay(check.day)} covers this organization. A day&apos;s
                root is made shortly after the day ends in UTC, and covers an organization once its
                events have been anchored.
              </p>
            </>
          ) : null}
          {check.status === 'stopped' || finding ? (
            <p className="wt-chain-verdict">
              <Mark result={result} />
              {TITLES[result]}
            </p>
          ) : null}
          {finding ? <p className="wt-chain-why">{finding.why}</p> : null}
          {result === 'failed' ? (
            <p>
              Do not rely on this organization&apos;s events yet. Verify the whole chain to find
              where it breaks, and compare it with your own logs.
            </p>
          ) : null}
        </div>
        {check.status === 'stopped' ? (
          <LoadError
            message={check.message}
            onRetry={() => {
              void run();
            }}
          />
        ) : null}
        {check.status === 'done' ? (
          <>
            <dl className="wt-links">
              <div>
                <dt>Root</dt>
                <dd>
                  <HashValue hash={check.answer.statement.root_hash} subject="the root" />
                </dd>
              </div>
              <div>
                <dt>Stored at</dt>
                <dd>
                  <code>{rootLocation(check.day)}</code>
                </dd>
              </div>
              <div>
                <dt>Made</dt>
                <dd>{formatInstant(check.answer.statement.computed_at, zone)}</dd>
              </div>
            </dl>
            <p className="wt-check-note">
              The proof and the root both came from the Waxtrail API. This page does not check the
              root&apos;s signature.
            </p>
          </>
        ) : null}
      </div>
    </Dialog>
  );
}
