/**
 * The organization's event total, and a check of its whole hash chain on
 * demand.
 */

import { usePolledQuery } from '@webbpulse/api-client/react';
import { Button, LoadError, Skeleton } from '@webbpulse/ui';
import { useEffect, useRef, useState } from 'react';

import { explain, hasStatus } from '../api/errors';
import type { Verification } from '../api/schemas';
import { useSession } from '../session';
import { FAILED_NEXT_STEP } from '../viewer/ChainCheck';
import { formatInstant, formatNumber, type TimeZoneChoice } from '../viewer/format';
import { Mark } from '../viewer/Mark';
import { Seal } from '../viewer/Seal';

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
  | { status: 'passed'; message: string }
  | {
      status: 'failed';
      message: string;
      /** The hash found where the chain broke, when the server named one. */
      brokenHash?: string;
    };

/**
 * Judges a finished walk. It passes only when the server recomputed every
 * event the walk set out to reach.
 *
 * @param walk - What the walk found.
 * @param zone - The zone times are written in.
 * @returns The result to show.
 */
function judge({ ok, toSeq, checked, checkpoint, broken }: Walk, zone: TimeZoneChoice): FullCheck {
  if (broken) {
    return {
      status: 'failed',
      message: `Hash check failed at event ${formatNumber(broken.seq)}: ${broken.reason}. ${FAILED_NEXT_STEP}`,
      ...(broken.actual_hash ? { brokenHash: broken.actual_hash } : {}),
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
      ? `${passed} They match the checkpoint anchored at event ${formatNumber(checkpoint.seq)} on ${formatInstant(checkpoint.anchored_at, zone)}.`
      : `${passed} There is no anchored checkpoint to compare them with yet.`,
  };
}

/** Props of {@link ChainStatus}. */
export interface ChainStatusProps {
  /** The zone times are written in. */
  zone: TimeZoneChoice;
}

/**
 * Shows how many events the organization has recorded and lets a person
 * recompute every link from the first event to the last.
 *
 * @param props - The zone times are written in.
 * @returns The status strip.
 */
export function ChainStatus({ zone }: ChainStatusProps) {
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
      setCheck(judge(walk, zone));
    } catch (error) {
      if (!controller.signal.aborted) {
        const reason = explain(error, 'The Waxtrail server could not be reached.');
        setCheck(
          hasStatus(error, 409)
            ? { status: 'failed', message: `Hash check failed. ${reason} ${FAILED_NEXT_STEP}` }
            : {
                status: 'unchecked',
                message:
                  walk.checked === 0
                    ? `Could not check. ${reason}`
                    : `Partly checked: events 1 to ${formatNumber(walk.checked)} of ${formatNumber(walk.toSeq)}. The rest could not be checked. ${reason}`,
              },
        );
      }
    }
  }

  if (head.data === null) {
    return head.error ? (
      <LoadError
        message={explain(head.error, 'The event total could not be loaded.')}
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
    <div className="wt-status" data-result={check.status}>
      <p className="wt-total">
        <strong>{formatNumber(total)}</strong> {total === 1 ? 'event' : 'events'} recorded
      </p>
      <p className="wt-verdict" role="status">
        {check.status === 'running'
          ? `Checked ${formatNumber(check.checked)} of ${formatNumber(check.total)}`
          : null}
        {check.status === 'idle' && total > 0 ? 'Chain not checked yet' : null}
        {'message' in check ? (
          <>
            {check.status === 'failed' && check.brokenHash ? (
              <span className="wt-seal-well">
                <Seal hash={check.brokenHash} size={56} state="cracked" />
              </span>
            ) : null}
            <Mark result={check.status} />
            <span>{check.message}</span>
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
