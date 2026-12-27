/**
 * The form that narrows the event list.
 */

import { usePolledQuery } from '@webbpulse/api-client/react';
import { Button, Dialog, Field, Input } from '@webbpulse/ui';
import { useRef, useState, type FormEvent } from 'react';
import { flushSync } from 'react-dom';

import type { Facets } from '../api/schemas';
import { usePhoneWidth } from '../phone';
import { useOrganizationId, useSession } from '../session';
import { useShortcuts } from '../shortcuts';
import { formatZone, type TimeZoneChoice } from '../viewer/format';
import {
  FILTER_LABELS,
  FILTER_PARAMS,
  filterProblem,
  toInstant,
  toTyped,
  writeFilters,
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

/**
 * Counts the filters that are set.
 *
 * @param values - The filters.
 * @returns How many are not empty.
 */
function countFilters(values: FilterValues): number {
  return FILTER_PARAMS.filter((name) => values[name] !== '').length;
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

/** Props of {@link FilterFields}. */
interface FilterFieldsProps extends EventFilterFormProps {
  /** Whether the fields can be seen, so their known values are worth reading. */
  open: boolean;
}

/**
 * Edits a copy of the applied filters and hands them back on submit. Give it a
 * `key` that changes with the applied filters and the zone, so it follows both.
 *
 * @param props - The applied filters, the apply handler, the zone and whether it shows.
 * @returns The fields.
 */
function FilterFields({ applied, onApply, zone, open }: FilterFieldsProps) {
  const [values, setValues] = useState<FilterValues>({
    ...applied,
    from: toTyped(applied.from, zone),
    to: toTyped(applied.to, zone),
  });
  const [submitted, setSubmitted] = useState(false);
  const { api, id } = useSession();
  const organizationId = useOrganizationId();
  const problem = submitted ? filterProblem(values) : null;
  const active = countFilters(applied);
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
    <form className="wt-filter-form" onSubmit={submit}>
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
  );
}

/**
 * Shows the filters: folded above the list, or on a phone behind a button that
 * opens them as a full-screen sheet.
 *
 * @param props - The applied filters, the apply handler and the zone.
 * @returns The filters.
 */
export function EventFilterForm({ applied, onApply, zone }: EventFilterFormProps) {
  const phone = usePhoneWidth();
  const active = countFilters(applied);
  const [open, setOpen] = useState(!phone && active > 0);
  const folded = useRef<HTMLDetailsElement>(null);
  useShortcuts({
    '/': () => {
      flushSync(() => {
        setOpen(true);
      });
      folded.current?.querySelector<HTMLElement>('input, button')?.focus();
      return true;
    },
  });
  const label = active > 0 ? `Filters (${String(active)})` : 'Filters';
  const fields = (
    <FilterFields
      key={`${zone}-${writeFilters(applied).toString()}`}
      applied={applied}
      open={open}
      zone={zone}
      onApply={(values) => {
        if (phone) {
          setOpen(false);
        }
        onApply(values);
      }}
    />
  );
  if (phone) {
    return (
      <Dialog
        open={open}
        onOpenChange={setOpen}
        className="wt-sheet"
        title="Filters"
        closeLabel="Close filters"
        trigger={
          <Button variant="outline" className="wt-filters-open">
            {label}
          </Button>
        }
      >
        {fields}
      </Dialog>
    );
  }
  return (
    <details
      ref={folded}
      className="wt-filters"
      open={open}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
      }}
    >
      <summary>{label}</summary>
      {fields}
    </details>
  );
}
