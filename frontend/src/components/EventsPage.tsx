/**
 * The events page: the filters, the list and the open event beside it.
 */

import { useInfiniteList, usePolledQuery } from '@webbpulse/api-client/react';
import {
  Button,
  CopyButton,
  Dialog,
  EmptyState,
  LoadError,
  SkeletonRows,
  Spinner,
} from '@webbpulse/ui';
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { explain, hasStatus } from '../api/errors';
import type { AuditEvent, EventCount } from '../api/schemas';
import { ONE_PANE_QUERY, usePhoneWidth } from '../phone';
import { useOrganizationId, useSession } from '../session';
import { useShortcuts } from '../shortcuts';
import type { ChainCheckState } from '../viewer/ChainCheck';
import { EventDetail } from '../viewer/EventDetail';
import { EventList } from '../viewer/EventList';
import { formatNumber, formatZone, type TimeZoneChoice } from '../viewer/format';
import { computeHash } from '../viewer/hash';
import { useTimeZoneChoice } from '../zone';
import { ChainStatus } from './ChainStatus';
import { EventFilterForm } from './EventFilterForm';
import { ExportEvents } from './ExportEvents';
import { hasLoneTargetId, readFilters, toEventFilters, writeFilters } from './filters';
import { EVENT_PARAM, eventsPath } from './organizations';

/** How often an open event is read again. It never changes, so rarely. */
const EVENT_REREAD_MS = 86_400_000;

/** How often the matching total is counted again. The list is read once too, so rarely. */
const COUNT_REREAD_MS = 86_400_000;

/**
 * Says how many events the filters match.
 *
 * @param count - The API's count.
 * @returns The words, which call a lower bound one.
 */
function describeCount({ total, total_is_lower_bound: atLeast }: EventCount): string {
  const noun = total === 1 ? 'event' : 'events';
  return `${atLeast ? 'At least ' : ''}${formatNumber(total)} matching ${noun}`;
}

/**
 * Reads the sequence of the open event from the address.
 *
 * @param params - The address's search parameters.
 * @returns The sequence, NaN when it cannot be one, or null when no event is open.
 */
function readSeq(params: URLSearchParams): number | null {
  const value = params.get(EVENT_PARAM);
  if (value === null) {
    return null;
  }
  const seq = /^[1-9]\d*$/.test(value) ? Number(value) : NaN;
  return Number.isSafeInteger(seq) ? seq : NaN;
}

/**
 * Builds the address that opens an event on its own, without the filters.
 *
 * @param event - The event.
 * @returns The absolute address.
 */
function eventLink(event: AuditEvent): string {
  const path = `${eventsPath(event.organization_id)}?${EVENT_PARAM}=${String(event.seq)}`;
  return new URL(path, window.location.origin).href;
}

/**
 * Finds the rows on the page, in list order.
 *
 * @returns Each row's button.
 */
function eventRows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('[data-seq] > button')];
}

/**
 * Moves the focus along the list. It starts from the focused row, else from the
 * open event, else from the top.
 *
 * @param step - One down, or minus one up.
 * @returns True when there was a row to move to.
 */
function moveAlong(step: 1 | -1): boolean {
  const rows = eventRows();
  const focused = rows.findIndex((row) => row === document.activeElement);
  const from =
    focused === -1 ? rows.findIndex((row) => row.getAttribute('aria-current') === 'true') : focused;
  const row = from === -1 ? rows[0] : rows[from + step];
  row?.focus();
  return row !== undefined;
}

/**
 * Says whether a row has the focus, which is when the arrow keys move along the
 * list rather than scroll.
 *
 * @returns True when one does.
 */
function isOnRow(): boolean {
  return eventRows().some((row) => row === document.activeElement);
}

/**
 * Gives the focus back to the list once an event closes. A row that already has
 * it keeps it, and is brought back into view if the list moved it out when it
 * widened. Otherwise the page scrolls to the row only where the event had
 * replaced the list, since beside it the list is still where the reader left it.
 *
 * @param seq - The event that closed.
 */
function returnToRow(seq: number): void {
  if (isOnRow()) {
    document.activeElement?.scrollIntoView({ block: 'nearest' });
    return;
  }
  document
    .querySelector<HTMLElement>(`[data-seq='${String(seq)}'] button`)
    ?.focus({ preventScroll: !window.matchMedia(ONE_PANE_QUERY).matches });
}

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
  const { api, id } = useSession();
  const organizationId = useOrganizationId();
  const [params, setParams] = useSearchParams();
  const [zone, setZone] = useTimeZoneChoice();
  const [generation, setGeneration] = useState(0);
  const applied = readFilters(params);
  const filtersKey = writeFilters(applied).toString();
  const selectedSeq = readSeq(params);
  const readable = selectedSeq !== null && !Number.isNaN(selectedSeq);
  const { items, error, hasMore, isLoading, isFetchingNext, retry, sentinelRef } =
    useInfiniteList<AuditEvent>({
      queryKey: ['events', id, organizationId, filtersKey, generation],
      fetchPage: (cursor, { signal }) =>
        api.listEvents(organizationId, toEventFilters(applied), cursor, signal),
    });
  const events = items ?? [];
  const count = usePolledQuery<EventCount>(
    ({ signal }) => api.countEvents(organizationId, toEventFilters(applied), signal),
    {
      queryKey: ['event-count', id, organizationId, filtersKey, generation],
      enabled: filtersKey !== '',
      intervalMs: COUNT_REREAD_MS,
      cacheTimeMs: 0,
    },
  );
  const matching = filtersKey === '' ? null : count.data;
  const listed = events.find((event) => event.seq === selectedSeq);
  const linked = usePolledQuery<{ event: AuditEvent | null }>(
    async ({ signal }) => ({
      event: await api.readEvent(organizationId, Number(selectedSeq), signal),
    }),
    {
      queryKey: ['event', id, organizationId, String(selectedSeq)],
      enabled: readable && !listed && !isLoading,
      intervalMs: EVENT_REREAD_MS,
    },
  );
  const selected = listed ?? linked.data?.event;
  const missing = !listed && (linked.data?.event === null || !readable);
  const stale = hasStatus(error, 400) && events.length > 0;
  const phone = usePhoneWidth();
  const pane = useRef<HTMLElement>(null);
  const opened = useRef<number | null>(null);

  useEffect(() => {
    if (selectedSeq !== null) {
      pane.current?.focus({ preventScroll: true });
    } else if (opened.current !== null) {
      returnToRow(opened.current);
    }
    opened.current = selectedSeq;
  }, [selectedSeq]);

  /** Reads the list again from the newest event. */
  function startAgain(): void {
    setGeneration(generation + 1);
  }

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

  useShortcuts({
    j: () => moveAlong(1),
    k: () => moveAlong(-1),
    ArrowDown: () => isOnRow() && moveAlong(1),
    ArrowUp: () => isOnRow() && moveAlong(-1),
    Escape: () => {
      if (selectedSeq !== null) {
        open(null);
      }
      return selectedSeq !== null;
    },
  });

  const detail =
    selectedSeq === null ? null : (
      <>
        <div className="wt-detail-actions">
          {selected ? (
            <CopyButton
              key={selected.seq}
              value={eventLink(selected)}
              label="Copy link"
              variant="ghost"
              size="sm"
            />
          ) : null}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              open(null);
            }}
          >
            {phone ? (
              <>
                <span aria-hidden="true">←</span> Back to events
              </>
            ) : (
              'Close'
            )}
          </Button>
        </div>
        {selected ? <OpenEvent key={selected.id} event={selected} zone={zone} /> : null}
        {!selected && !missing && !linked.error ? <Spinner label="Loading the event" /> : null}
        {missing ? (
          <EmptyState
            title={readable ? `Event ${formatNumber(selectedSeq)} not found` : 'Event not found'}
            message="This organization has no event with that number. Check the link, or switch to another organization."
          />
        ) : null}
        {!selected && !missing && linked.error ? (
          <LoadError
            message={explain(linked.error, 'The event could not be loaded.')}
            retrying={linked.isFetching}
            onRetry={() => {
              void linked.refetch();
            }}
          />
        ) : null}
      </>
    );

  return (
    <div className="wt-events-page" data-open={selectedSeq !== null}>
      <div className="wt-list-pane">
        <header className="wt-page-head">
          <h2>Events</h2>
          <p className="wt-match-count" role="status">
            {matching && matching.total > 0 ? describeCount(matching) : null}
          </p>
          <ZoneSwitch zone={zone} onChange={setZone} />
        </header>
        <ChainStatus zone={zone} />
        <EventFilterForm
          applied={applied}
          zone={zone}
          onApply={(values) => {
            setParams(writeFilters(values));
          }}
        />
        {hasLoneTargetId(params) ? (
          <p className="wt-filter-note">
            This link has a target ID but no target type, so it is not applied. Set both under
            Filters.
          </p>
        ) : null}
        <ExportEvents
          key={`${id}-${organizationId}`}
          filters={toEventFilters(applied)}
          zone={zone}
        />
        {isLoading ? <SkeletonRows count={8} label="Loading events" /> : null}
        {items !== null && events.length === 0 ? (
          filtersKey === '' ? (
            <EmptyState
              title="No events yet"
              message="This organization has nothing recorded. Send an event with this organization ID and it appears here."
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
          hasOlder={hasMore}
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
              : 'That is the oldest matching event.'}
          </p>
        ) : null}
      </div>
      {detail === null || phone ? null : (
        <aside ref={pane} tabIndex={-1} className="wt-detail-pane" aria-label="Open event">
          {detail}
        </aside>
      )}
      {phone ? (
        <Dialog
          open={detail !== null}
          onOpenChange={() => {
            open(null);
          }}
          className="wt-sheet wt-event-sheet"
          title="Open event"
          hideTitle
          hideClose
        >
          {detail}
        </Dialog>
      ) : null}
    </div>
  );
}
