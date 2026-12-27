/**
 * The event filters as the address bar holds them.
 */

import type { EventFilters } from '../api/waxtrail';
import type { TimeZoneChoice } from '../viewer/format';

/** The filter names used in the console's address. */
export const FILTER_PARAMS = ['actor', 'action', 'target_type', 'target_id', 'from', 'to'] as const;

/** One filter's name in the console's address. */
export type FilterParam = (typeof FILTER_PARAMS)[number];

/**
 * The filters: every field present, empty when unset. In the address the times
 * are instants, so a link means the same in every zone; in the form they are
 * the local times a `datetime-local` input holds.
 */
export type FilterValues = Record<FilterParam, string>;

/** What each filter is called on screen. */
export const FILTER_LABELS: Readonly<Record<FilterParam, string>> = {
  actor: 'Actor ID',
  action: 'Action',
  target_type: 'Target type',
  target_id: 'Target ID',
  from: 'From',
  to: 'To',
};

/**
 * Reads one filter from the address, without the spaces around it.
 *
 * @param params - The address's search parameters.
 * @param name - The filter to read.
 * @returns The trimmed value, empty when it is unset or only spaces.
 */
function readParam(params: URLSearchParams, name: FilterParam): string {
  return (params.get(name) ?? '').trim();
}

/**
 * Tells whether the address names a target ID without its type. The API needs
 * both, so that ID filters nothing.
 *
 * @param params - The address's search parameters.
 * @returns True when the target ID stands alone.
 */
export function hasLoneTargetId(params: URLSearchParams): boolean {
  return readParam(params, 'target_id') !== '' && readParam(params, 'target_type') === '';
}

/**
 * Reads the filters from the address.
 *
 * @param params - The address's search parameters.
 * @returns Every filter that applies, empty when unset or when it is a target ID alone.
 */
export function readFilters(params: URLSearchParams): FilterValues {
  return {
    actor: readParam(params, 'actor'),
    action: readParam(params, 'action'),
    target_type: readParam(params, 'target_type'),
    target_id: hasLoneTargetId(params) ? '' : readParam(params, 'target_id'),
    from: toInstant(readParam(params, 'from'), 'local'),
    to: toInstant(readParam(params, 'to'), 'local'),
  };
}

/**
 * Writes the filters as search parameters, leaving out the empty ones.
 *
 * @param values - The filters as typed.
 * @returns The search parameters.
 */
export function writeFilters(values: FilterValues): URLSearchParams {
  const params = new URLSearchParams();
  for (const name of FILTER_PARAMS) {
    const value = values[name].trim();
    if (value !== '') {
      params.set(name, value);
    }
  }
  return params;
}

/**
 * Reads a typed date and time as an instant.
 *
 * @param typed - The value of a `datetime-local` input.
 * @param zone - The zone it was typed in.
 * @returns The ISO 8601 instant, or an empty string when it is empty or malformed.
 */
export function toInstant(typed: string, zone: TimeZoneChoice): string {
  const time = new Date(typed !== '' && zone === 'utc' ? `${typed}Z` : typed);
  return typed === '' || Number.isNaN(time.getTime()) ? '' : time.toISOString();
}

/**
 * Writes an instant as a `datetime-local` input holds it.
 *
 * @param instant - An ISO 8601 instant, or empty.
 * @param zone - The zone to write it in.
 * @returns The input's value, empty when the instant is empty or malformed.
 */
export function toTyped(instant: string, zone: TimeZoneChoice): string {
  const time = new Date(instant);
  if (instant === '' || Number.isNaN(time.getTime())) {
    return '';
  }
  const offset = zone === 'utc' ? 0 : time.getTimezoneOffset() * 60_000;
  return new Date(time.getTime() - offset).toISOString().slice(0, 16);
}

/**
 * Turns the filters in the address into the ones the API takes.
 *
 * @param values - The filters, their times as instants.
 * @returns The set filters only.
 */
export function toEventFilters(values: FilterValues): EventFilters {
  return {
    ...(values.actor ? { actor: values.actor } : {}),
    ...(values.action ? { action: values.action } : {}),
    ...(values.target_type ? { targetType: values.target_type } : {}),
    ...(values.target_type && values.target_id ? { targetId: values.target_id } : {}),
    ...(values.from ? { from: values.from } : {}),
    ...(values.to ? { to: values.to } : {}),
  };
}

/**
 * Says what stops a filter set from being applied.
 *
 * @param values - The filters as typed.
 * @returns The problem beside the field it belongs to, or null when there is none.
 */
export function filterProblem(
  values: FilterValues,
): { field: FilterParam; message: string } | null {
  if (values.target_id.trim() !== '' && values.target_type.trim() === '') {
    return { field: 'target_type', message: 'Add the target type to filter by target ID.' };
  }
  if (values.from !== '' && values.to !== '' && new Date(values.to) <= new Date(values.from)) {
    return { field: 'to', message: 'Choose a time after From.' };
  }
  return null;
}

/**
 * Puts the filters an API request carries into words.
 *
 * @param filters - The filters.
 * @param writeInstant - Writes a time for the reader.
 * @returns Each set filter's label and value, in the form's order.
 */
export function describeFilters(
  filters: EventFilters,
  writeInstant: (instant: string) => string,
): { label: string; value: string }[] {
  const values: Record<FilterParam, string | undefined> = {
    actor: filters.actor,
    action: filters.action,
    target_type: filters.targetType,
    target_id: filters.targetId,
    from: filters.from && writeInstant(filters.from),
    to: filters.to && writeInstant(filters.to),
  };
  return FILTER_PARAMS.flatMap((name) => {
    const value = values[name];
    return value ? [{ label: FILTER_LABELS[name], value }] : [];
  });
}
