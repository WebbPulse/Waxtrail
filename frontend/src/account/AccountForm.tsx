/**
 * The form every account page is made of.
 */

import { Button, Field, Input } from '@webbpulse/ui';
import type { ReactNode } from 'react';

/** Props of {@link AccountField}. */
export interface AccountFieldProps {
  /** The label. */
  label: string;
  /** What the field holds, which also tells a password manager what to fill. */
  kind: 'email' | 'current-password' | 'new-password';
  /** The text. */
  value: string;
  /** Stores the text. */
  onChange: (value: string) => void;
  /** A sentence under the field. */
  hint?: string;
}

/**
 * Renders a required email or password field.
 *
 * @param props - The label, the kind and the text.
 * @returns The field.
 */
export function AccountField({ label, kind, value, onChange, hint }: AccountFieldProps) {
  return (
    <Field label={label} required hint={hint}>
      {(control) => (
        <Input
          {...control}
          type={kind === 'email' ? 'email' : 'password'}
          required
          autoComplete={kind}
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        />
      )}
    </Field>
  );
}

/** Props of {@link AccountForm}. */
export interface AccountFormProps {
  /** The submit button's text. */
  action: string;
  /** True while the request is in flight. */
  busy: boolean;
  /** True when the form cannot be sent yet. */
  disabled?: boolean;
  /** Why the last request failed, or null. */
  problem: string | null;
  /** Sends the form. */
  onSubmit: () => void;
  /** The fields. */
  children: ReactNode;
}

/**
 * Renders fields, the last problem and a submit button.
 *
 * @param props - The fields and the request's state.
 * @returns The form.
 */
export function AccountForm({
  action,
  busy,
  disabled = false,
  problem,
  onSubmit,
  children,
}: AccountFormProps) {
  return (
    <form
      className="wt-account-form"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      {children}
      {problem === null ? null : (
        <p role="alert" className="wt-dialog-error">
          {problem}
        </p>
      )}
      <Button type="submit" loading={busy} disabled={disabled}>
        {action}
      </Button>
    </form>
  );
}
