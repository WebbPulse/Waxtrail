/**
 * A picker over the values an organization's events have used, which still
 * takes any other exact value.
 */

import { Combobox, type FieldControlProps } from '@webbpulse/ui';

/** Props of {@link KnownValuePicker}. */
export interface KnownValuePickerProps {
  /** The ids and flags the field gives its control. */
  control: FieldControlProps;
  /** What the search field and the list are called. */
  label: string;
  /** Shown while nothing is chosen. */
  placeholder?: string | undefined;
  /** The known values, or undefined until they are read. */
  known?: readonly string[] | undefined;
  /** Whether the organization has more values than are listed. */
  truncated: boolean;
  /** Whether the known values could not be read. */
  failed: boolean;
  /** The chosen value, or empty for none. */
  value: string;
  /** Called with the chosen value, or empty when it is cleared. */
  onChange: (value: string) => void;
}

/**
 * Says what is missing from the list, if anything is.
 *
 * @param props - The known values and how their reading went.
 * @returns The note, or null when the list is whole or still being read.
 */
function listNote({
  known,
  truncated,
  failed,
}: Pick<KnownValuePickerProps, 'known' | 'truncated' | 'failed'>): string | null {
  if (known === undefined) {
    return failed ? 'The known values could not be loaded. Type an exact value.' : null;
  }
  return truncated ? 'Some values are not listed. Type an exact value to use it.' : null;
}

/**
 * Picks one known value, or takes the one typed. Picking the chosen value again
 * clears it.
 *
 * @param props - The known values, the choice and its handler.
 * @returns The picker.
 */
export function KnownValuePicker({
  control,
  label,
  placeholder,
  known,
  truncated,
  failed,
  value,
  onChange,
}: KnownValuePickerProps) {
  const values = known ?? [];
  const listed = value === '' || values.includes(value) ? values : [value, ...values];
  const note = listNote({ known, truncated, failed });
  return (
    <Combobox
      {...control}
      size="sm"
      label={label}
      placeholder={placeholder}
      searchPlaceholder="Search or type an exact value"
      options={listed.map((option) => ({ value: option, label: option }))}
      loading={known === undefined && !failed}
      loadingMessage="Loading known values"
      emptyMessage="No known values. Type an exact value."
      footer={note === null ? undefined : <p className="wt-picker-note">{note}</p>}
      clearable
      value={value === '' ? null : value}
      onValueChange={(next) => {
        onChange(next ?? '');
      }}
      onCreate={(text) => {
        onChange(text.trim());
      }}
      createLabel={(text) => `Use “${text.trim()}”`}
    />
  );
}
