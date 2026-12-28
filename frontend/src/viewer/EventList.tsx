/**
 * The event list: one organization's events, newest first, drawn along the
 * hash chain that joins them. It takes only props, so the console and the
 * embeddable viewer share it.
 */

import { Badge } from '@webbpulse/ui';
import { memo, useCallback, useEffect, useMemo, useRef, type ReactNode } from 'react';

import type { AuditEvent, Outcome } from '../api/schemas';
import {
  formatDay,
  formatInstant,
  formatNumber,
  formatTime,
  formatZone,
  type TimeZoneChoice,
} from './format';
import { Mark } from './Mark';
import { SpineSeal } from './Seal';

/** Props of {@link EventList}. */
export interface EventListProps {
  /** The events to draw, newest first. */
  events: readonly AuditEvent[];
  /** The sequence of the open event, or null when none is open. */
  selectedSeq: number | null;
  /** Called with the event a person opens. */
  onSelect: (event: AuditEvent) => void;
  /** Whether older events can still load, so the last day's size is not known yet. */
  hasOlder: boolean;
  /** The zone days and times are written in. */
  zone: TimeZoneChoice;
}

/** How many rows the browser draws or skips together. One by one, thousands of rows slow scrolling. */
const BLOCK_ROWS = 50;

/** The height of a one-line row, which stands in for a block's rows until they are drawn. */
const ROW_REM = 2.75;

/** The events of one day. */
interface Day {
  label: string;
  zone: string;
  events: AuditEvent[];
}

/**
 * Groups events that are next to each other by the day they happened.
 *
 * @param events - The events in list order.
 * @param zone - The zone whose days they are.
 * @returns The days in list order.
 */
function byDay(events: readonly AuditEvent[], zone: TimeZoneChoice): Day[] {
  const days: Day[] = [];
  for (const event of events) {
    const label = formatDay(event.occurred_at, zone);
    const last = days.at(-1);
    if (last?.label === label) {
      last.events.push(event);
    } else {
      days.push({ label, zone: formatZone(event.occurred_at, zone), events: [event] });
    }
  }
  return days;
}

/**
 * Splits a day's events into blocks. They fill from the newest, so loading older
 * events leaves the earlier blocks as they are.
 *
 * @param events - The day's events in list order.
 * @returns The blocks in list order.
 */
function toBlocks(events: readonly AuditEvent[]): AuditEvent[][] {
  return Array.from({ length: Math.ceil(events.length / BLOCK_ROWS) }, (_, at) =>
    events.slice(at * BLOCK_ROWS, (at + 1) * BLOCK_ROWS),
  );
}

/** Props of {@link OutcomeBadge}. */
export interface OutcomeBadgeProps {
  /** How the event ended. */
  outcome: Outcome;
}

/**
 * Marks an event that did not succeed. A success carries no mark, so the
 * exceptions stand out.
 *
 * @param props - The outcome.
 * @returns The badge, or nothing for a success.
 */
export function OutcomeBadge({ outcome }: OutcomeBadgeProps): ReactNode {
  if (outcome === 'succeeded') {
    return null;
  }
  return (
    <span className="wt-outcome" data-outcome={outcome}>
      <Mark result={outcome === 'denied' ? 'event-denied' : 'event-failed'} />
      {outcome === 'denied' ? 'Denied' : 'Failed'}
    </span>
  );
}

/** How a row is joined to the next older one. */
type ChainLink = 'joined' | 'gap' | 'end';

/** Props of {@link EventRow}. */
interface EventRowProps {
  /** The event to draw. */
  event: AuditEvent;
  /** How it is joined to the next older row. */
  link: ChainLink;
  /** Its place in the day, from 1. */
  position: number;
  /** How many events the day has, or -1 while more of it can load. */
  size: number;
  /** Whether it is the open event. */
  current: boolean;
  /** Called with the event when a person opens it. */
  onOpen: (event: AuditEvent) => void;
  /** The zone its time is written in. */
  zone: TimeZoneChoice;
}

/**
 * Draws one event. It draws again only when its own props change, so a long
 * list does not redraw every row when one opens or more load.
 *
 * @param props - The event, its place in the list and the open handler.
 * @returns The row.
 */
const EventRow = memo(function EventRow({
  event,
  link,
  position,
  size,
  current,
  onOpen,
  zone,
}: EventRowProps) {
  return (
    <li
      role="listitem"
      aria-posinset={position}
      aria-setsize={size}
      data-seq={event.seq}
      data-link={link}
    >
      <button
        type="button"
        className="wt-event"
        aria-current={current ? 'true' : undefined}
        onClick={() => {
          onOpen(event);
        }}
      >
        <span className="wt-event-seal">
          <SpineSeal />
        </span>
        <span className="wt-event-seq">{formatNumber(event.seq)}</span>
        <span className="wt-event-main">
          <span className="wt-event-action">{event.action}</span>
          <OutcomeBadge outcome={event.outcome} />
          {event.dry_run ? <Badge variant="outline">Dry run</Badge> : null}
          <span className="wt-event-who">
            {event.actor.name ?? event.actor.id}
            {event.target ? (
              <>
                <span aria-hidden="true"> → </span>
                <span className="wt-visually-hidden"> on </span>
                {event.target.label ?? event.target.id}
              </>
            ) : null}
          </span>
        </span>
        <time dateTime={event.occurred_at} title={formatInstant(event.occurred_at, zone)}>
          {formatTime(event.occurred_at, zone)}
        </time>
      </button>
    </li>
  );
});

/**
 * Says how an event is joined to the next older one in the list.
 *
 * @param event - The event.
 * @param older - The next older event in the list, if there is one.
 * @returns The link.
 */
function linkTo(event: AuditEvent, older: AuditEvent | undefined): ChainLink {
  if (older === undefined) {
    return 'end';
  }
  return older.seq === event.seq - 1 ? 'joined' : 'gap';
}

/**
 * Draws the events grouped by day, each with a seal on the line beside them.
 * The line is solid between events that are neighbours in the chain and dashed
 * where filters hide the events in between.
 *
 * Every loaded row stays in the document, so find in page and the keyboard
 * reach all of them. The style sheet lets the browser skip the blocks of rows
 * out of view. Skipped rows are not in the accessibility tree either, so each
 * row states its own place in the day for screen readers.
 *
 * @param props - The events, the open one and the open handler.
 * @returns The list.
 */
export function EventList({ events, selectedSeq, onSelect, hasOlder, zone }: EventListProps) {
  const latestSelect = useRef(onSelect);
  useEffect(() => {
    latestSelect.current = onSelect;
  }, [onSelect]);
  const open = useCallback((event: AuditEvent) => {
    latestSelect.current(event);
  }, []);
  const days = useMemo(() => byDay(events, zone), [events, zone]);
  return (
    <div className="wt-events">
      {days.map((day, index) => (
        <section key={`${day.label}-${String(day.events[0]?.seq)}`} aria-label={day.label}>
          <div className="wt-day">
            <h3>{day.label}</h3>
            <span>Times in {day.zone}</span>
          </div>
          <div role="list">
            {toBlocks(day.events).map((block, at) => (
              <ol
                key={block[0]?.id}
                role="presentation"
                className="wt-event-rows"
                style={{ containIntrinsicBlockSize: `auto ${String(block.length * ROW_REM)}rem` }}
              >
                {block.map((event, row) => {
                  const position = at * BLOCK_ROWS + row + 1;
                  return (
                    <EventRow
                      key={event.id}
                      event={event}
                      link={linkTo(event, day.events[position] ?? days[index + 1]?.events[0])}
                      position={position}
                      size={hasOlder && index === days.length - 1 ? -1 : day.events.length}
                      current={event.seq === selectedSeq}
                      onOpen={open}
                      zone={zone}
                    />
                  );
                })}
              </ol>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
