/**
 * Sign-in with an API key. The API has no user accounts yet, so a key is what
 * identifies a reader.
 */

import { Button, Field, Input } from '@webbpulse/ui';
import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';

import { explain, hasStatus } from '../api/errors';
import { REFERENCE_PATH } from './organizations';

/** Props of {@link SignInPage}. */
export interface SignInPageProps {
  /** Tries the key; rejects when the API refuses it. */
  onSignIn: (apiKey: string) => Promise<void>;
}

/**
 * Asks for an API key and tries it against the API.
 *
 * @param props - The sign-in handler.
 * @returns The page.
 */
export function SignInPage({ onSignIn }: SignInPageProps) {
  const [apiKey, setApiKey] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  /**
   * Tries the typed key.
   *
   * @param event - The form's submit event.
   */
  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSignIn(apiKey.trim());
    } catch (failure) {
      setBusy(false);
      setError(
        hasStatus(failure, 401)
          ? 'That API key was not accepted. Check that it is complete and has not been revoked.'
          : explain(failure, 'Waxtrail could not be reached. Try again.'),
      );
    }
  }

  return (
    <form
      className="wt-sign-in"
      onSubmit={(event) => {
        void submit(event);
      }}
    >
      <h2>Open an audit trail</h2>
      <p>
        Reading events needs a key with <code>events:read</code>. Managing keys also needs{' '}
        <code>org:manage</code>. The key stays in this tab and is forgotten on reload.
      </p>
      <Field label="API key" required error={error ?? undefined}>
        {(control) => (
          <Input
            {...control}
            type="password"
            required
            autoComplete="off"
            value={apiKey}
            onChange={(event) => {
              setApiKey(event.target.value);
            }}
          />
        )}
      </Field>
      <Button type="submit" loading={busy}>
        Open
      </Button>
      <p>
        <Link to={REFERENCE_PATH}>Read the API reference</Link>
      </p>
    </form>
  );
}
