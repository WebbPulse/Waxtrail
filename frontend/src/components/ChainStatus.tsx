/**
 * The organization's event total, and a check of its whole hash chain on
 * demand.
 */

import { errorMessage } from '@webbpulse/api-client';
import { usePolledQuery } from '@webbpulse/api-client/react';
import { Button, LoadError, Skeleton } from '@webbpulse/ui';
import { useEffect, useRef, useState } from 'react';

import type { Verification } from '../api/schemas';
import { useSession } from '../session';
import { formatInstant, formatNumber } from '../viewer/format';

/** What walking the whole chain found. */
interface Walk {
  /** The last sequence the walk set out to reach. */
  toSeq: number;
  /** How many events the server recomputed. */
  checked: number;
  /** The newest checkpoint the chain was compared with, if any. */
  checkpoint: Verification['checkpoint'];
  /** Whether every page so far passed. */
  ok: boolean;
  /** Where the chain broke, if it did. */
  broken: Verification['broken_link'];
}

/** Where the whole-chain check stands. */
type FullCheck =
  | { status: 'idle' }
  | { status: 'running'; checked: number; total: number }
  | { status: 'unchecked'; message: string }
  | { status: 'passed' | 'failed'; message: string };

/**
 * Judges a finished walk. It passes only when the server recomputed every
 * event the walk set out to reach.
 *
 * @param walk - What the walk found.
 * @returns The result to show.
 */
function judge({ ok, toSeq, checked, checkpoint, broken }: Walk): FullCheck {
  if (broken) {
    return {
      status: 'failed',
      message: `Hash check failed at event ${formatNumber(broken.seq)}: ${broken.reason}.`,
    };
  }
  if (!ok || checked !== toSeq) {
    return {
      status: 'unchecked',
      message: `Not fully checked. The server covered ${formatNumber(checked)} of ${formatNumber(toSeq)} events.`,
    };
  }
  const passed = `Hash check passed. The Waxtrail server recomputed events 1 to ${formatNumber(toSeq)}.`;
  return {
    status: 'passed',
    message: checkpoint?.matches
      ? `${passed} They match the checkpoint anchored at event ${formatNumber(checkpoint.seq)} on ${formatInstant(checkpoint.anchored_at)}.`
      : `${passed} There is no anchored checkpoint to compare them with yet.`,
  };
}

/**
 * Shows how many events the organization has recorded and lets a person
 * recompute every link from the first event to the last.
 *
 * @returns The status strip.
 */
export function ChainStatus() {
  const { api, id, organizationId } = useSession();
  const [check, setCheck] = useState<FullCheck>({ status: 'idle' });
  const running = useRef<AbortController | null>(null);
  const head = usePolledQuery<Verification>(
    ({ signal }) => api.verify(organizationId, { fromSeq: 1, toSeq: 1 }, signal),
    { queryKey: ['head', id, organizationId] },
  );

  useEffect(
    () => () => {
      running.current?.abort();
    },
    [],
  );

  /** Walks the chain page by page until it ends or breaks. */
  async function verifyAll(): Promise<void> {
    const controller = new AbortController();
    running.current = controller;
    const walk: Walk = {
      ok: true,
      toSeq: 0,
      checked: 0,
      checkpoint: null,
      broken: null,
    };
    let next: number | null = 1;
    setCheck({ status: 'running', checked: 0, total: head.data?.head.seq ?? 0 });
    try {
      while (next !== null) {
        const page: Verification = await api.verify(
          organizationId,
          { fromSeq: next, ...(walk.toSeq === 0 ? {} : { toSeq: walk.toSeq }) },
          controller.signal,
        );
        walk.toSeq ||= page.head.seq;
        walk.ok = page.ok;
        walk.checked += page.checked;
        walk.checkpoint = page.checkpoint ?? walk.checkpoint;
        walk.broken = page.broken_link;
        next = page.ok ? (page.next_from_seq ?? null) : null;
        setCheck({ status: 'running', checked: walk.checked, total: walk.toSeq });
      }
      setCheck(judge(walk));
    } catch (error) {
      if (!controller.signal.aborted) {
        const reason = errorMessage(error, 'The Waxtrail server could not be reached.');
        setCheck({ status: 'unchecked', message: `Not checked. ${reason}` });
      }
    }
  }

  if (head.data === null) {
    return head.error ? (
      <LoadError
        message={errorMessage(head.error, 'The event total could not be loaded.')}
        retrying={head.isFetching}
        onRetry={() => {
          void head.refetch();
        }}
      />
    ) : (
      <Skeleton className="wt-skeleton-strip" />
    );
  }

  const total = head.data.head.seq;
  return (
    <div className="wt-status">
      <p className="wt-total">
        <strong>{formatNumber(total)}</strong> {total === 1 ? 'event' : 'events'} recorded
      </p>
      <p className="wt-verdict" role="status" data-result={check.status}>
        {check.status === 'running'
          ? `Checked ${formatNumber(check.checked)} of ${formatNumber(check.total)}`
          : null}
        {'message' in check ? (
          <>
            <span className="wt-seal" aria-hidden="true" />
            {check.message}
          </>
        ) : null}
      </p>
      {total > 0 ? (
        <Button
          variant="outline"
          size="sm"
          loading={check.status === 'running'}
          onClick={() => {
            void verifyAll();
          }}
        >
          Verify whole chain
        </Button>
      ) : null}
    </div>
  );
}
