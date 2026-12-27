/**
 * The events page: the filters, the list and the open event beside it.
 */

import { useInfiniteList } from '@webbpulse/api-client/react';
import { Button, EmptyState, LoadError, SkeletonRows, Spinner } from '@webbpulse/ui';
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { explain, hasStatus } from '../api/errors';
import type { AuditEvent } from '../api/schemas';
import { useSession } from '../session';
import type { ChainCheckState } from '../viewer/ChainCheck';
import { EventDetail } from '../viewer/EventDetail';
import { EventList } from '../viewer/EventList';
import { formatNumber, formatZone, type TimeZoneChoice } from '../viewer/format';
import { computeHash } from '../viewer/hash';
import { useTimeZoneChoice } from '../zone';
import { ChainStatus } from './ChainStatus';
import { EventFilterForm } from './EventFilterForm';
import { readFilters, toEventFilters, writeFilters } from './filters';

/** The search parameter naming the open event by its sequence. */
export const EVENT_PARAM = 'event';

/** Props of {@link OpenEvent}. */
interface OpenEventProps {
  /** The event to show. */
  event: AuditEvent;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
}

/**
 * Shows one event and checks it on demand: the browser recomputes its hash, and
 * the server confirms its link to the event before.
 *
 * @param props - The event and the zone.
 * @returns The detail.
 */
function OpenEvent({ event, zone }: OpenEventProps) {
  const { api } = useSession();
  const [chain, setChain] = useState<ChainCheckState>({ status: 'idle' });

  /** Runs both checks. */
  async function check(): Promise<void> {
    setChain({ status: 'checking' });
    try {
      const [recomputed, verification] = await Promise.all([
        computeHash(event),
        api.verify(event.organization_id, { fromSeq: event.seq, toSeq: event.seq }),
      ]);
      setChain({ status: 'done', recomputed, verification });
    } catch (error) {
      setChain({ status: 'failed', message: explain(error, 'The event could not be checked.') });
    }
  }

  return (
    <EventDetail
      event={event}
      chain={chain}
      zone={zone}
      onCheck={() => {
        void check();
      }}
    />
  );
}

/** Props of {@link ZoneSwitch}. */
interface ZoneSwitchProps {
  /** The chosen zone. */
  zone: TimeZoneChoice;
  /** Called with the zone a person picks. */
  onChange: (zone: TimeZoneChoice) => void;
}

/**
 * Switches every time on the page between the reader's zone and UTC.
 *
 * @param props - The choice and its handler.
 * @returns The switch.
 */
function ZoneSwitch({ zone, onChange }: ZoneSwitchProps) {
  const local = `Local (${formatZone(new Date().toISOString(), 'local')})`;
  return (
    <div className="wt-zone" role="group" aria-label="Time zone">
      {(['local', 'utc'] as const).map((choice) => (
        <Button
          key={choice}
          size="sm"
          variant={zone === choice ? 'secondary' : 'ghost'}
          aria-pressed={zone === choice}
          onClick={() => {
            onChange(choice);
          }}
        >
          {choice === 'utc' ? 'UTC' : local}
        </Button>
      ))}
    </div>
  );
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
  const [zone, setZone] = useTimeZoneChoice();
  const [generation, setGeneration] = useState(0);
  const applied = readFilters(params);
  const filtersKey = writeFilters(applied).toString();
  const selectedSeq = params.has(EVENT_PARAM) ? Number(params.get(EVENT_PARAM)) : null;
  const { items, error, hasMore, isLoading, isFetchingNext, retry, sentinelRef } =
    useInfiniteList<AuditEvent>({
      queryKey: ['events', id, organizationId, filtersKey, generation],
      fetchPage: (cursor, { signal }) =>
        api.listEvents(organizationId, toEventFilters(applied), cursor, signal),
    });
  const events = items ?? [];
  const stale = hasStatus(error, 400) && events.length > 0;
  const pane = useRef<HTMLElement>(null);
  const opened = useRef<number | null>(null);

  useEffect(() => {
    if (selectedSeq !== null) {
      pane.current?.focus({ preventScroll: true });
    } else if (opened.current !== null) {
      document
        .querySelector<HTMLElement>(`[data-seq='${String(opened.current)}'] button`)
        ?.focus({ preventScroll: true });
    }
    opened.current = selectedSeq;
  }, [selectedSeq]);

  /** Reads the list again from the newest event. */
  function startAgain(): void {
    setGeneration(generation + 1);
  }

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
    <div
      className="wt-events-page"
      data-open={selectedSeq !== null}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && selectedSeq !== null) {
          open(null);
        }
      }}
    >
      <div className="wt-list-pane">
        <header className="wt-page-head">
          <h2>Events</h2>
          <ZoneSwitch zone={zone} onChange={setZone} />
        </header>
        <ChainStatus zone={zone} />
        <EventFilterForm
          key={`${zone}-${filtersKey}`}
          applied={applied}
          zone={zone}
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
          zone={zone}
          onSelect={(event) => {
            open(event.seq);
          }}
        />
        {error ? (
          <LoadError
            message={
              stale
                ? 'The list has moved on since it was loaded. Try again to start from the newest event.'
                : explain(error, 'The events could not be loaded.')
            }
            onRetry={stale ? startAgain : retry}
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
        <aside ref={pane} tabIndex={-1} className="wt-detail-pane" aria-label="Open event">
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
          {selected ? <OpenEvent key={selected.id} event={selected} zone={zone} /> : null}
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
