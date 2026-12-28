/**
 * Asks for a password reset, and sets the new password from the mailed link.
 */

import { readLinkToken, RESET_PASSWORD_PATH } from '@webbpulse/auth';
import { useAuthClient } from '@webbpulse/auth/react';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import { AccountField, AccountForm } from './AccountForm';
import { FORGOT_PASSWORD_PATH, type SignInNotice } from './client';
import { explainMail, PASSWORDS_DIFFER, RESET_REQUESTED } from './messages';
import { useMailedLink } from './useMailedLink';
import { useSubmission } from './useSubmission';

/**
 * Asks for a reset link. The answer is the same for every address.
 *
 * @returns The page.
 */
export function ForgotPasswordPage() {
  const auth = useAuthClient();
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const { busy, problem, submit } = useSubmission(explainMail);
  return (
    <section className="wt-sign-in">
      <h2>Reset your password</h2>
      <AccountForm
        action="Send a reset link"
        busy={busy}
        problem={problem}
        onSubmit={() => {
          void submit(async () => {
            setSent(false);
            const outcome = await auth.requestPasswordReset({ email: email.trim() });
            setSent(outcome.ok);
            return outcome.ok ? null : outcome.message;
          });
        }}
      >
        <AccountField label="Email" kind="email" value={email} onChange={setEmail} />
      </AccountForm>
      {sent ? <p role="status">{RESET_REQUESTED}</p> : null}
      <p>
        <Link to="/">Go to sign-in</Link>
      </p>
    </section>
  );
}

/**
 * Sets a new password with the token of the mailed link.
 *
 * @returns The page.
 */
export function ResetPasswordPage() {
  const url = useMailedLink();
  const auth = useAuthClient();
  const navigate = useNavigate();
  const [password, setPassword] = useState('');
  const [repeated, setRepeated] = useState('');
  const { busy, problem, submit } = useSubmission(explainMail);
  const token = readLinkToken({ expectedPath: RESET_PASSWORD_PATH, url });
  if (token === null) {
    return (
      <section className="wt-sign-in">
        <h2>This link is incomplete</h2>
        <p>
          Open the whole link from the email, or{' '}
          <Link to={FORGOT_PASSWORD_PATH}>ask for a new one</Link>.
        </p>
      </section>
    );
  }
  return (
    <section className="wt-sign-in">
      <h2>Choose a new password</h2>
      <p>Saving it signs you out everywhere else.</p>
      <AccountForm
        action="Save password"
        busy={busy}
        problem={problem}
        onSubmit={() => {
          void submit(async () => {
            if (password !== repeated) {
              return PASSWORDS_DIFFER;
            }
            const outcome = await auth.confirmPasswordReset({ token, newPassword: password });
            if (!outcome.ok) {
              return outcome.message;
            }
            await navigate('/', {
              replace: true,
              state: { notice: 'reset' satisfies SignInNotice },
            });
            return null;
          });
        }}
      >
        <AccountField
          label="New password"
          kind="new-password"
          hint="At least 8 characters."
          value={password}
          onChange={setPassword}
        />
        <AccountField
          label="Repeat the password"
          kind="new-password"
          value={repeated}
          onChange={setRepeated}
        />
      </AccountForm>
      <p>
        <Link to={FORGOT_PASSWORD_PATH}>Ask for a new link</Link>
      </p>
    </section>
  );
}
