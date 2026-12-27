/**
 * The form that narrows the event list.
 */

import { usePolledQuery } from '@webbpulse/api-client/react';
import { Button, Field, Input } from '@webbpulse/ui';
import { useState, type FormEvent } from 'react';

import type { Facets } from '../api/schemas';
import { useOrganizationId, useSession } from '../session';
import { formatZone, type TimeZoneChoice } from '../viewer/format';
import {
  FILTER_LABELS,
  FILTER_PARAMS,
  filterProblem,
  toInstant,
  toTyped,
  type FilterParam,
  type FilterValues,
} from './filters';
import { KnownValuePicker } from './KnownValuePicker';

/** How often the known values are read again while the filters are open. */
const FACETS_REREAD_MS = 300_000;

/** Props of {@link EventFilterForm}. */
export interface EventFilterFormProps {
  /** The filters the list is showing. */
  applied: FilterValues;
  /** Called with the filters to show. */
  onApply: (values: FilterValues) => void;
  /** The zone the times are typed in. */
  zone: TimeZoneChoice;
}

/** The filters picked from known values, and where the API lists those. */
const KNOWN_VALUES: Partial<Record<FilterParam, 'actions' | 'target_types'>> = {
  action: 'actions',
  target_type: 'target_types',
};

/** Each field's placeholder and input type. */
const FIELDS: Record<FilterParam, { placeholder?: string; type?: string }> = {
  actor: { placeholder: 'user_…' },
  action: { placeholder: 'Any action' },
  target_type: { placeholder: 'Any type' },
  target_id: { placeholder: 'iss_…' },
  from: { type: 'datetime-local' },
  to: { type: 'datetime-local' },
};

/**
 * Names the time zone a typed time is read in, which can change with its date.
 *
 * @param typed - The value of a `datetime-local` input, or empty.
 * @param zone - The zone.
 * @returns The zone's short name.
 */
function zoneOf(typed: string, zone: TimeZoneChoice): string {
  return formatZone(toInstant(typed, zone) || new Date().toISOString(), zone);
}

/** No filters. */
const NO_FILTERS: FilterValues = {
  actor: '',
  action: '',
  target_type: '',
  target_id: '',
  from: '',
  to: '',
};

/**
 * Edits a copy of the applied filters and hands them back on submit. Give it a
 * `key` that changes with the applied filters and the zone, so it follows both.
 *
 * @param props - The applied filters, the apply handler and the zone.
 * @returns The form.
 */
export function EventFilterForm({ applied, onApply, zone }: EventFilterFormProps) {
  const [values, setValues] = useState<FilterValues>({
    ...applied,
    from: toTyped(applied.from, zone),
    to: toTyped(applied.to, zone),
  });
  const [submitted, setSubmitted] = useState(false);
  const { api, id } = useSession();
  const organizationId = useOrganizationId();
  const problem = submitted ? filterProblem(values) : null;
  const active = FILTER_PARAMS.filter((name) => applied[name] !== '').length;
  const [open, setOpen] = useState(active > 0);
  const facets = usePolledQuery<Facets>(({ signal }) => api.readFacets(organizationId, signal), {
    queryKey: ['facets', id, organizationId],
    enabled: open,
    intervalMs: FACETS_REREAD_MS,
  });

  /**
   * Applies the filters when they make sense together.
   *
   * @param event - The form's submit event.
   */
  function submit(event: FormEvent): void {
    event.preventDefault();
    setSubmitted(true);
    if (filterProblem(values) === null) {
      onApply({
        ...values,
        from: toInstant(values.from, zone),
        to: toInstant(values.to, zone),
      });
    }
  }

  return (
    <details
      className="wt-filters"
      open={open}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
      }}
    >
      <summary>{active > 0 ? `Filters (${String(active)})` : 'Filters'}</summary>
      <form onSubmit={submit}>
        {FILTER_PARAMS.map((name) => (
          <Field
            key={name}
            label={FILTER_LABELS[name]}
            hint={
              FIELDS[name].type === 'datetime-local'
                ? `In ${zoneOf(values[name], zone)}`
                : 'Exact match'
            }
            error={problem?.field === name ? problem.message : undefined}
          >
            {(control) => {
              const listed = KNOWN_VALUES[name];
              return listed ? (
                <KnownValuePicker
                  control={control}
                  label={FILTER_LABELS[name]}
                  placeholder={FIELDS[name].placeholder}
                  known={facets.data?.[listed]}
                  truncated={facets.data?.truncated ?? false}
                  failed={facets.error !== null}
                  value={values[name]}
                  onChange={(value) => {
                    setValues({ ...values, [name]: value });
                  }}
                />
              ) : (
                <Input
                  {...control}
                  size="sm"
                  name={name}
                  type={FIELDS[name].type ?? 'text'}
                  placeholder={FIELDS[name].placeholder}
                  autoComplete="off"
                  spellCheck={false}
                  value={values[name]}
                  onChange={(event) => {
                    setValues({ ...values, [name]: event.target.value });
                  }}
                />
              );
            }}
          </Field>
        ))}
        <div className="wt-filter-actions">
          <Button type="submit" size="sm">
            Apply filters
          </Button>
          {active > 0 ? (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                onApply(NO_FILTERS);
              }}
            >
              Clear
            </Button>
          ) : null}
        </div>
      </form>
    </details>
  );
}
