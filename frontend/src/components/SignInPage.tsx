/**
 * Sign-in with an API key. The API has no user accounts yet, so a key and an
 * organization ID are what identifies a reader.
 */

import { Button, Field, Input } from '@webbpulse/ui';
import { useState, type FormEvent } from 'react';

import { explain, hasStatus } from '../api/errors';
import type { Credentials } from '../session';

/** Props of {@link SignInPage}. */
export interface SignInPageProps {
  /** Tries the credentials; rejects when the API refuses them. */
  onSignIn: (credentials: Credentials) => Promise<void>;
}

/**
 * Asks for an API key and an organization and tries them against the API.
 *
 * @param props - The sign-in handler.
 * @returns The page.
 */
export function SignInPage({ onSignIn }: SignInPageProps) {
  const [apiKey, setApiKey] = useState('');
  const [organizationId, setOrganizationId] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  /**
   * Tries the typed credentials.
   *
   * @param event - The form's submit event.
   */
  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSignIn({ apiKey: apiKey.trim(), organizationId: organizationId.trim() });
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
      <Field label="Organization ID" required hint="The organization_id your events are sent with.">
        {(control) => (
          <Input
            {...control}
            required
            autoComplete="off"
            spellCheck={false}
            value={organizationId}
            onChange={(event) => {
              setOrganizationId(event.target.value);
            }}
          />
        )}
      </Field>
      <Button type="submit" loading={busy}>
        Open
      </Button>
    </form>
  );
}
