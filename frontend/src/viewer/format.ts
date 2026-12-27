/**
 * How the viewer writes times, hashes and stored values.
 */

/** Whether times are written in the reader's own zone or in UTC. */
export type TimeZoneChoice = 'local' | 'utc';

/** The formatters of one zone. */
interface Formatters {
  day: Intl.DateTimeFormat;
  time: Intl.DateTimeFormat;
  zone: Intl.DateTimeFormat;
  full: Intl.DateTimeFormat;
}

/**
 * Builds the formatters of one zone.
 *
 * @param timeZone - The zone, or undefined for the reader's own.
 * @returns The formatters.
 */
function formattersFor(timeZone: string | undefined): Formatters {
  return {
    day: new Intl.DateTimeFormat(undefined, {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      timeZone,
    }),
    time: new Intl.DateTimeFormat(undefined, {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
      timeZone,
    }),
    zone: new Intl.DateTimeFormat(undefined, { timeZoneName: 'short', timeZone }),
    full: new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'long', timeZone }),
  };
}

const FORMATTERS: Record<TimeZoneChoice, Formatters> = {
  local: formattersFor(undefined),
  utc: formattersFor('UTC'),
};
const NUMBER = new Intl.NumberFormat();

/**
 * Writes the day an instant falls on.
 *
 * @param iso - An ISO 8601 instant.
 * @param zone - The zone to write it in.
 * @returns The day.
 */
export function formatDay(iso: string, zone: TimeZoneChoice): string {
  return FORMATTERS[zone].day.format(new Date(iso));
}

/**
 * Names a zone as it stands at an instant, such as PST or PDT.
 *
 * @param iso - An ISO 8601 instant.
 * @param zone - The zone.
 * @returns The zone's short name.
 */
export function formatZone(iso: string, zone: TimeZoneChoice): string {
  return (
    FORMATTERS[zone].zone.formatToParts(new Date(iso)).find((part) => part.type === 'timeZoneName')
      ?.value ?? ''
  );
}

/**
 * Writes an instant's time of day to the second.
 *
 * @param iso - An ISO 8601 instant.
 * @param zone - The zone to write it in.
 * @returns The time.
 */
export function formatTime(iso: string, zone: TimeZoneChoice): string {
  return FORMATTERS[zone].time.format(new Date(iso));
}

/**
 * Writes an instant in full, with its time zone.
 *
 * @param iso - An ISO 8601 instant.
 * @param zone - The zone to write it in.
 * @returns The date and time.
 */
export function formatInstant(iso: string, zone: TimeZoneChoice): string {
  return FORMATTERS[zone].full.format(new Date(iso));
}

/**
 * Writes a whole number with the reader's digit grouping.
 *
 * @param value - The number.
 * @returns The grouped digits.
 */
export function formatNumber(value: number): string {
  return NUMBER.format(value);
}

/**
 * Shortens a hash to its two ends.
 *
 * @param hash - The hash in hexadecimal.
 * @returns The first and last characters, or the hash itself when it is short.
 */
export function shortHash(hash: string): string {
  return hash.length <= 16 ? hash : `${hash.slice(0, 8)}…${hash.slice(-6)}`;
}

/**
 * Writes a stored value on one line, text without quotes.
 *
 * @param value - The value, or undefined when the field was absent.
 * @returns The text, or null when there is no value.
 */
export function formatValue(value: unknown): string | null {
  if (value === undefined) {
    return null;
  }
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** One field that an event changed. */
export interface FieldChange {
  /** The field's name. */
  field: string;
  /** The value before, or undefined when it was absent. */
  before: unknown;
  /** The value after, or undefined when it was removed. */
  after: unknown;
}

/**
 * Narrows a value to a plain object.
 *
 * @param value - Any value.
 * @returns The object, or an empty one when the value is not an object.
 */
function fieldsOf(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? { ...value } : {};
}

/**
 * Lists the top-level fields that differ between two recorded states.
 *
 * @param before - The state before the event.
 * @param after - The state after the event.
 * @returns The changed fields, in name order.
 */
export function changedFields(before: unknown, after: unknown): FieldChange[] {
  const old = fieldsOf(before);
  const current = fieldsOf(after);
  return [...new Set([...Object.keys(old), ...Object.keys(current)])]
    .filter((field) => JSON.stringify(old[field]) !== JSON.stringify(current[field]))
    .sort()
    .map((field) => ({ field, before: old[field], after: current[field] }));
}
