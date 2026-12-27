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
  | {
      status: 'stopped';
      message: string;
      /** The check to continue, if it can be. */
      runId?: string;
    };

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
    return 'The result could not be recorded yet. Try again in a few seconds.';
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
 * Each opening reads its own list, so a check recorded since is never missing.
 *
 * @param props - The zone and the handlers.
 * @returns The dialog.
 */
export function CheckHistory({ zone, onRecorded, onClose }: CheckHistoryProps) {
  const { api, id } = useSession();
  const organizationId = useOrganizationId();
  const [listId, setListId] = useState(() => crypto.randomUUID());
  const [recording, setRecording] = useState<Recording>({ status: 'idle' });
  const running = useRef<AbortController | null>(null);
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
   * @param stoppedId - The stopped check to continue. A new one starts when absent.
   */
  async function record(stoppedId?: string): Promise<void> {
    const controller = new AbortController();
    running.current = controller;
    setRecording({ status: 'running', run: null });
    let runId = stoppedId;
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
      const lost = hasStatus(failure, 409) || hasStatus(failure, 404);
      setRecording({
        status: 'stopped',
        message: explainStop(failure),
        ...(runId === undefined || lost ? {} : { runId }),
      });
    } finally {
      onRecorded();
      if (!controller.signal.aborted) {
        setListId(crypto.randomUUID());
      }
    }
  }

  const progress = recording.status === 'running' ? recording.run : null;
  const stoppedId = recording.status === 'stopped' ? recording.runId : undefined;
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
            void record(stoppedId);
          }}
        >
          {stoppedId === undefined ? 'Record a check' : 'Continue check'}
        </Button>
        <p role="status">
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
              <span className="wt-check-note">Asked for with key {run.key_id}</span>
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
