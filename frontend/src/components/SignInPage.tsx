/**
 * Sign-in with an account, or with an API key instead.
 */

import { useAuthClient } from '@webbpulse/auth/react';
import { Button, Field, Input } from '@webbpulse/ui';
import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';

import { AccountField, AccountForm } from '../account/AccountForm';
import { FORGOT_PASSWORD_PATH, SIGN_UP_PATH, type SignInNotice } from '../account/client';
import { explainAccount, SIGN_IN_REFUSED, UNREACHABLE } from '../account/messages';
import { useSubmission } from '../account/useSubmission';
import { explain, hasStatus } from '../api/errors';
import { REFERENCE_PATH } from './organizations';

/** Props of {@link SignInPage}. */
export interface SignInPageProps {
  /** True when an account's session ended by itself. */
  ended: boolean;
  /** Tries the key; rejects when the API refuses it. */
  onKey: (apiKey: string) => Promise<void>;
  /** Opens the account that was just signed in. */
  onSignedIn: (email: string) => Promise<void>;
}

/** What each piece of news says. */
const NOTICES: Readonly<Record<SignInNotice, string>> = {
  verified: 'Your address is confirmed. Sign in to carry on.',
  reset: 'Your new password is saved. Sign in with it.',
};

/**
 * Reads the news another page left for this one.
 *
 * @param state - The history entry's state, which anything may have written.
 * @returns The sentence to show, or null.
 */
function readNotice(state: unknown): string | null {
  if (typeof state !== 'object' || state === null || !('notice' in state)) {
    return null;
  }
  const { notice } = state;
  return notice === 'verified' || notice === 'reset' ? NOTICES[notice] : null;
}

/**
 * Words a refused API key.
 *
 * @param error - The error.
 * @returns The sentence to show.
 */
function explainKey(error: unknown): string {
  return hasStatus(error, 401)
    ? 'That API key was not accepted. Check that it is complete and has not been revoked.'
    : explain(error, UNREACHABLE);
}

/**
 * Words a refused sign-in, the same for every reason an account has.
 *
 * @param error - The error.
 * @returns The sentence to show.
 */
function explainSignIn(error: unknown): string {
  return hasStatus(error, 401) ? SIGN_IN_REFUSED : explainAccount(error);
}

/** Props of {@link KeyForm}. */
interface KeyFormProps {
  /** Tries the key; rejects when the API refuses it. */
  onKey: (apiKey: string) => Promise<void>;
}

/**
 * Asks for an API key and tries it against the API.
 *
 * @param props - The handler.
 * @returns The form.
 */
function KeyForm({ onKey }: KeyFormProps) {
  const [apiKey, setApiKey] = useState('');
  const { busy, problem, submit } = useSubmission(explainKey);
  return (
    <form
      className="wt-account-form wt-key-form"
      onSubmit={(event) => {
        event.preventDefault();
        void submit(async () => {
          await onKey(apiKey.trim());
          return null;
        });
      }}
    >
      <h3>Or use a key</h3>
      <p>
        Reading events needs a key with <code>events:read</code>. Managing keys also needs{' '}
        <code>org:manage</code>. The key stays in this tab and is forgotten on reload.
      </p>
      <Field label="API key" required error={problem ?? undefined}>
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
      <Button type="submit" variant="outline" loading={busy}>
        Open
      </Button>
    </form>
  );
}

/**
 * Asks for an email and a password, with an API key as the other way in. It
 * renders in place of the page that was asked for, so signing in leads there.
 *
 * @param props - Why the page shows, and the handlers.
 * @returns The page.
 */
export function SignInPage({ ended, onKey, onSignedIn }: SignInPageProps) {
  const auth = useAuthClient();
  const notice = readNotice(useLocation().state);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const { busy, problem, submit } = useSubmission(explainSignIn);
  return (
    <section className="wt-sign-in">
      <h2>Open an audit trail</h2>
      {ended ? (
        <p role="status">Your session has ended. Sign in to go back to where you were.</p>
      ) : notice === null ? null : (
        <p role="status">{notice}</p>
      )}
      <AccountForm
        action="Sign in"
        busy={busy}
        problem={problem}
        onSubmit={() => {
          void submit(async () => {
            const address = email.trim();
            const outcome = await auth.login({ email: address, password });
            if (outcome.mfaRequired) {
              return 'This account needs a second factor, which the console cannot ask for yet.';
            }
            await onSignedIn(address);
            return null;
          });
        }}
      >
        <AccountField label="Email" kind="email" value={email} onChange={setEmail} />
        <AccountField
          label="Password"
          kind="current-password"
          value={password}
          onChange={setPassword}
        />
      </AccountForm>
      <p className="wt-account-links">
        <Link to={SIGN_UP_PATH}>Create an account</Link>
        <Link to={FORGOT_PASSWORD_PATH}>Forgot your password?</Link>
      </p>
      <KeyForm onKey={onKey} />
      <p>
        <Link to={REFERENCE_PATH}>Read the API reference</Link>
      </p>
    </section>
  );
}
