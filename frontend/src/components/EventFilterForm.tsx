/**
 * The form that narrows the event list.
 */

import { Button, Field, Input } from '@webbpulse/ui';
import { useState, type FormEvent } from 'react';

import { formatZone } from '../viewer/format';
import { FILTER_PARAMS, filterProblem, type FilterParam, type FilterValues } from './filters';

/** Props of {@link EventFilterForm}. */
export interface EventFilterFormProps {
  /** The filters the list is showing. */
  applied: FilterValues;
  /** Called with the filters to show. */
  onApply: (values: FilterValues) => void;
}

/** Each field's label, placeholder and input type. */
const FIELDS: Record<FilterParam, { label: string; placeholder?: string; type?: string }> = {
  actor: { label: 'Actor ID', placeholder: 'user_…' },
  action: { label: 'Action', placeholder: 'issue.created' },
  target_type: { label: 'Target type', placeholder: 'issue' },
  target_id: { label: 'Target ID', placeholder: 'iss_…' },
  from: { label: 'From', type: 'datetime-local' },
  to: { label: 'To', type: 'datetime-local' },
};

/**
 * Names the time zone a typed time is read in, which can change with its date.
 *
 * @param local - The value of a `datetime-local` input, or empty.
 * @returns The zone's short name.
 */
function zoneOf(local: string): string {
  return formatZone(local === '' ? new Date().toISOString() : local);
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
 * `key` that changes with the applied filters, so it follows the address.
 *
 * @param props - The applied filters and the apply handler.
 * @returns The form.
 */
export function EventFilterForm({ applied, onApply }: EventFilterFormProps) {
  const [values, setValues] = useState(applied);
  const [submitted, setSubmitted] = useState(false);
  const problem = submitted ? filterProblem(values) : null;
  const active = FILTER_PARAMS.filter((name) => applied[name] !== '').length;

  /**
   * Applies the filters when they make sense together.
   *
   * @param event - The form's submit event.
   */
  function submit(event: FormEvent): void {
    event.preventDefault();
    setSubmitted(true);
    if (filterProblem(values) === null) {
      onApply(values);
    }
  }

  return (
    <details className="wt-filters" open={active > 0 || undefined}>
      <summary>
        Filters
        {active > 0 ? <span className="wt-filter-count">{active} on</span> : null}
      </summary>
      <form onSubmit={submit}>
        {FILTER_PARAMS.map((name) => (
          <Field
            key={name}
            label={FIELDS[name].label}
            hint={
              FIELDS[name].type === 'datetime-local' ? `In ${zoneOf(values[name])}` : 'Exact match'
            }
            error={problem?.field === name ? problem.message : undefined}
          >
            {(control) => (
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
            )}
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
