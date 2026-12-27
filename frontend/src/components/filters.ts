/**
 * The event filters as the address bar holds them.
 */

import type { EventFilters } from '../api/waxtrail';

/** The filter names used in the console's address. */
export const FILTER_PARAMS = ['actor', 'action', 'target_type', 'target_id', 'from', 'to'] as const;

/** One filter's name in the console's address. */
export type FilterParam = (typeof FILTER_PARAMS)[number];

/** The filters as typed: every field present, empty when unset. */
export type FilterValues = Record<FilterParam, string>;

/**
 * Reads the filters from the address.
 *
 * @param params - The address's search parameters.
 * @returns Every filter, empty when unset.
 */
export function readFilters(params: URLSearchParams): FilterValues {
  return {
    actor: params.get('actor') ?? '',
    action: params.get('action') ?? '',
    target_type: params.get('target_type') ?? '',
    target_id: params.get('target_id') ?? '',
    from: params.get('from') ?? '',
    to: params.get('to') ?? '',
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
 * Reads a local date and time as an instant.
 *
 * @param local - The value of a `datetime-local` input.
 * @returns The ISO 8601 instant, or undefined when it is empty or malformed.
 */
function toInstant(local: string): string | undefined {
  const time = new Date(local);
  return local === '' || Number.isNaN(time.getTime()) ? undefined : time.toISOString();
}

/**
 * Turns the filters as typed into the ones the API takes.
 *
 * @param values - The filters as typed.
 * @returns The set filters only.
 */
export function toEventFilters(values: FilterValues): EventFilters {
  const from = toInstant(values.from);
  const to = toInstant(values.to);
  return {
    ...(values.actor ? { actor: values.actor } : {}),
    ...(values.action ? { action: values.action } : {}),
    ...(values.target_type ? { targetType: values.target_type } : {}),
    ...(values.target_type && values.target_id ? { targetId: values.target_id } : {}),
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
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
