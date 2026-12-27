/**
 * The events page: the filters, the list and the open event beside it.
 */

import { errorMessage } from '@webbpulse/api-client';
import { useInfiniteList, usePolledQuery } from '@webbpulse/api-client/react';
import { Button, EmptyState, LoadError, SkeletonRows, Spinner } from '@webbpulse/ui';
import { useSearchParams } from 'react-router-dom';

import type { AuditEvent, Verification } from '../api/schemas';
import { useSession } from '../session';
import type { ChainCheckState } from '../viewer/ChainCheck';
import { EventDetail } from '../viewer/EventDetail';
import { EventList } from '../viewer/EventList';
import { formatNumber } from '../viewer/format';
import { ChainStatus } from './ChainStatus';
import { EventFilterForm } from './EventFilterForm';
import { readFilters, toEventFilters, writeFilters } from './filters';

/** The search parameter naming the open event by its sequence. */
export const EVENT_PARAM = 'event';

/** Props of {@link OpenEvent}. */
interface OpenEventProps {
  /** The event to show. */
  event: AuditEvent;
}

/**
 * Shows one event and checks its place in the hash chain.
 *
 * @param props - The event.
 * @returns The detail.
 */
function OpenEvent({ event }: OpenEventProps) {
  const { api, id } = useSession();
  const check = usePolledQuery<Verification>(
    ({ signal }) =>
      api.verify(event.organization_id, { fromSeq: event.seq, toSeq: event.seq }, signal),
    { queryKey: ['verify', id, event.organization_id, event.seq] },
  );
  const chain: ChainCheckState = check.data
    ? { status: 'done', verification: check.data }
    : check.error
      ? {
          status: 'failed',
          message: errorMessage(check.error, 'The hash chain could not be checked.'),
          retry: () => {
            void check.refetch();
          },
        }
      : { status: 'checking' };
  return <EventDetail event={event} chain={chain} />;
}

/**
 * Lists the organization's events, reading more as the reader scrolls. The
 * filters and the open event live in the address, so a view can be linked to.
 *
 * @returns The page.
 */
export function EventsPage() {
  const { api, id, organizationId } = useSession();
  const [params, setParams] = useSearchParams();
  const applied = readFilters(params);
  const filtersKey = writeFilters(applied).toString();
  const selectedSeq = params.has(EVENT_PARAM) ? Number(params.get(EVENT_PARAM)) : null;
  const { items, error, hasMore, isLoading, isFetchingNext, retry, sentinelRef } =
    useInfiniteList<AuditEvent>({
      queryKey: ['events', id, organizationId, filtersKey],
      fetchPage: (cursor, { signal }) =>
        api.listEvents(organizationId, toEventFilters(applied), cursor, signal),
    });
  const events = items ?? [];
  const selected = events.find((event) => event.seq === selectedSeq);

  /**
   * Opens an event, or closes the open one.
   *
   * @param seq - The event's sequence, or null to close.
   */
  function open(seq: number | null): void {
    const next = writeFilters(applied);
    if (seq !== null) {
      next.set(EVENT_PARAM, String(seq));
    }
    setParams(next, { preventScrollReset: true });
  }

  return (
    <div className="wt-events-page" data-open={selectedSeq !== null}>
      <div className="wt-list-pane">
        <header className="wt-page-head">
          <h2>Events</h2>
          <p className="wt-org" title="Organization">
            {organizationId}
          </p>
        </header>
        <ChainStatus />
        <EventFilterForm
          key={filtersKey}
          applied={applied}
          onApply={(values) => {
            setParams(writeFilters(values));
          }}
        />
        {isLoading ? <SkeletonRows count={8} label="Loading events" /> : null}
        {items !== null && events.length === 0 ? (
          filtersKey === '' ? (
            <EmptyState
              title="No events yet"
              message="Events appear here once this organization sends its first one. If you expected some, check the organization ID."
            />
          ) : (
            <EmptyState
              title="No matching events"
              message="Filters match exact values. Check the spelling or clear them."
              action={
                <Button
                  variant="outline"
                  onClick={() => {
                    setParams(new URLSearchParams());
                  }}
                >
                  Clear filters
                </Button>
              }
            />
          )
        ) : null}
        <EventList
          events={events}
          selectedSeq={selectedSeq}
          onSelect={(event) => {
            open(event.seq);
          }}
        />
        {error ? (
          <LoadError
            message={errorMessage(error, 'The events could not be loaded.')}
            onRetry={retry}
          />
        ) : null}
        {hasMore ? <div ref={sentinelRef} /> : null}
        {isFetchingNext ? <Spinner label="Loading older events" /> : null}
        {events.length > 0 && !hasMore ? (
          <p className="wt-list-end">
            {filtersKey === ''
              ? 'That is the start of the chain.'
              : `${formatNumber(events.length)} matching ${events.length === 1 ? 'event' : 'events'}.`}
          </p>
        ) : null}
      </div>
      {selectedSeq === null ? null : (
        <aside className="wt-detail-pane" aria-label="Open event">
          <Button
            className="wt-close"
            variant="ghost"
            size="sm"
            onClick={() => {
              open(null);
            }}
          >
            Close
          </Button>
          {selected ? <OpenEvent key={selected.id} event={selected} /> : null}
          {!selected && isLoading ? <Spinner label="Loading the event" /> : null}
          {!selected && !isLoading ? (
            <EmptyState
              title={`Event ${params.get(EVENT_PARAM) ?? ''} is not in this list`}
              message="It may be older than the events loaded so far, or hidden by the filters. Scroll further back or clear the filters."
            />
          ) : null}
        </aside>
      )}
    </div>
  );
}
