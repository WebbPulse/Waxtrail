/**
 * The recorded checks of the organization's chain, and a way to record one more.
 */

import { useInfiniteList } from '@webbpulse/api-client/react';
import { Button, Dialog, LoadError, SkeletonRows, Spinner } from '@webbpulse/ui';
import { useEffect, useRef, useState } from 'react';

import { explain, hasStatus } from '../api/errors';
import type { CheckRun } from '../api/schemas';
import { useOrganizationId, useSession } from '../session';
import { formatNumber, type TimeZoneChoice } from '../viewer/format';
import { Mark } from '../viewer/Mark';
import { describeCheck } from './check-runs';
import { ACCOUNT_ORGANIZATION } from './organizations';

/** Where recording a check stands. */
type Recording =
  | { status: 'idle' }
  | { status: 'running'; run: CheckRun | null }
  | { status: 'stopped'; message: string };

/**
 * Explains why recording a check stopped. A 409 here means the check was
 * continued elsewhere, not that an event failed.
 *
 * @param error - The error.
 * @returns The sentence to show.
 */
function explainStop(error: unknown): string {
  if (hasStatus(error, 409)) {
    return 'This check is already being continued somewhere else. Look for its result in the list.';
  }
  if (hasStatus(error, 503)) {
    return 'The result could not be recorded yet. Wait a few seconds, then continue the check from the list.';
  }
  return `The check stopped. ${explain(error, 'The Waxtrail server could not be reached.')}`;
}

/** Props of {@link CheckHistory}. */
export interface CheckHistoryProps {
  /** The zone times are written in. */
  zone: TimeZoneChoice;
  /** Called when a recorded check has started, moved or ended. */
  onRecorded: () => void;
  /** Called when the reader closes the history. */
  onClose: () => void;
}

/**
 * Lists past checks, newest first, reading more as the reader scrolls.
 * Recording one leaves a permanent event, so it is its own button and says so.
 * An unfinished one can be continued here with the key that started it, which is the
 * only key the server accepts for it. That button goes away while the check runs, so
 * focus moves to the progress line.
 * Each opening reads its own list, so a check recorded since is never missing.
 *
 * @param props - The zone and the handlers.
 * @returns The dialog.
 */
export function CheckHistory({ zone, onRecorded, onClose }: CheckHistoryProps) {
  const { api, id, identity } = useSession();
  const organizationId = useOrganizationId();
  const [listId, setListId] = useState(() => crypto.randomUUID());
  const [recording, setRecording] = useState<Recording>({ status: 'idle' });
  const running = useRef<AbortController | null>(null);
  const status = useRef<HTMLParagraphElement>(null);
  const { items, error, hasMore, isLoading, isFetchingNext, retry, sentinelRef } =
    useInfiniteList<CheckRun>({
      queryKey: ['checks', id, organizationId, listId],
      fetchPage: (cursor, { signal }) => api.listChecks(organizationId, { cursor }, signal),
    });

  useEffect(
    () => () => {
      running.current?.abort();
    },
    [],
  );

  /**
   * Records a check page by page until it ends.
   *
   * @param unfinishedId - The unfinished check to continue. A new one starts when absent.
   */
  async function record(unfinishedId?: string): Promise<void> {
    const controller = new AbortController();
    running.current = controller;
    setRecording({ status: 'running', run: null });
    let runId = unfinishedId;
    try {
      let run: CheckRun;
      do {
        run = await api.recordCheck(organizationId, runId, controller.signal);
        runId = run.run_id;
        setRecording({ status: 'running', run });
      } while (run.status === 'unfinished');
      setRecording({ status: 'idle' });
    } catch (failure) {
      if (controller.signal.aborted) {
        return;
      }
      setRecording({ status: 'stopped', message: explainStop(failure) });
    } finally {
      onRecorded();
      if (!controller.signal.aborted) {
        setListId(crypto.randomUUID());
      }
    }
  }

  const progress = recording.status === 'running' ? recording.run : null;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
      title="Check history"
      description="Recorded checks of every event, from the first to the newest at the time. Each is listed for 400 days."
    >
      <div className="wt-check-record">
        <p className="wt-check-note">
          Recording a check adds a permanent event with its result to the{' '}
          <code>{ACCOUNT_ORGANIZATION}</code> organization.
        </p>
        <Button
          variant="outline"
          size="sm"
          loading={recording.status === 'running'}
          onClick={() => {
            void record();
          }}
        >
          Record a check
        </Button>
        {recording.status === 'running' ? (
          <p className="wt-check-note">
            Closing this stops the check. You can continue it from the list later.
          </p>
        ) : null}
        <p role="status" ref={status} tabIndex={-1}>
          {recording.status === 'running' && !progress ? 'Checking…' : null}
          {progress
            ? `Checked ${formatNumber(progress.checked)} of ${formatNumber(progress.head_seq)}`
            : null}
          {recording.status === 'stopped' ? recording.message : null}
        </p>
      </div>
      {isLoading ? <SkeletonRows count={3} label="Loading checks" /> : null}
      {items?.length === 0 ? <p>Never checked on the record.</p> : null}
      <ul className="wt-checks" aria-label="Recorded checks">
        {(items ?? []).map((run) => {
          const { result, title, when, finding } = describeCheck(run, zone);
          return (
            <li key={run.run_id} data-result={result}>
              <Mark result={result} />
              <strong>{title}</strong>
              <span>
                {result === 'unchecked' ? 'Started' : 'Ended'} {when}
              </span>
              <span>{finding}</span>
              <span className="wt-check-note">
                {run.key_id.startsWith('user:')
                  ? 'Asked for by a signed-in account'
                  : `Asked for with key ${run.key_id}`}
              </span>
              {run.status === 'unfinished' &&
              run.key_id === identity.key_id &&
              recording.status !== 'running' ? (
                <Button
                  variant="outline"
                  size="sm"
                  aria-label={`Continue the check started ${when}`}
                  onClick={() => {
                    status.current?.focus();
                    void record(run.run_id);
                  }}
                >
                  Continue
                </Button>
              ) : null}
            </li>
          );
        })}
      </ul>
      {error ? (
        <LoadError
          message={explain(error, 'The recorded checks could not be loaded.')}
          onRetry={retry}
        />
      ) : null}
      {hasMore ? <div ref={sentinelRef} /> : null}
      {isFetchingNext ? <Spinner label="Loading older checks" /> : null}
    </Dialog>
  );
}
