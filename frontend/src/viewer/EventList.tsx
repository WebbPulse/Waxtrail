/**
 * The event list: one organization's events, newest first, drawn along the
 * hash chain that joins them. It takes only props, so the console and the
 * embeddable viewer share it.
 */

import { Badge } from '@webbpulse/ui';
import type { ReactNode } from 'react';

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
  /** The zone days and times are written in. */
  zone: TimeZoneChoice;
}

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

/**
 * Draws the events grouped by day, each with a seal on the line beside them.
 * The line is solid between events that are neighbours in the chain and dashed
 * where filters hide the events in between.
 *
 * @param props - The events, the open one and the open handler.
 * @returns The list.
 */
export function EventList({ events, selectedSeq, onSelect, zone }: EventListProps) {
  const nextOlder = new Map(events.map((event, index) => [event.seq, events[index + 1]?.seq]));
  return (
    <div className="wt-events">
      {byDay(events, zone).map((day) => (
        <section key={`${day.label}-${String(day.events[0]?.seq)}`} aria-label={day.label}>
          <div className="wt-day">
            <h3>{day.label}</h3>
            <span>Times in {day.zone}</span>
          </div>
          <ol className="wt-event-rows">
            {day.events.map((event) => {
              const older = nextOlder.get(event.seq);
              const link = older === undefined ? 'end' : older === event.seq - 1 ? 'joined' : 'gap';
              return (
                <li key={event.id} data-seq={event.seq} data-link={link}>
                  <button
                    type="button"
                    className="wt-event"
                    aria-current={event.seq === selectedSeq ? 'true' : undefined}
                    onClick={() => {
                      onSelect(event);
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
                    <time
                      dateTime={event.occurred_at}
                      title={formatInstant(event.occurred_at, zone)}
                    >
                      {formatTime(event.occurred_at, zone)}
                    </time>
                  </button>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </div>
  );
}
