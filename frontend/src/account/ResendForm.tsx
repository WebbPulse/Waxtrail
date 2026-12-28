/**
 * Asks for another confirmation link.
 */

import { useAuthClient, useEmailVerificationResend } from '@webbpulse/auth/react';
import { useState } from 'react';

import { AccountField, AccountForm } from './AccountForm';
import { explainMail, LINK_REQUESTED } from './messages';
import { useSubmission } from './useSubmission';

/** Props of {@link ResendForm}. */
export interface ResendFormProps {
  /** The address to start with. */
  email?: string;
}

/**
 * Renders the form, which waits a minute between two links.
 *
 * @param props - The address to start with.
 * @returns The form.
 */
export function ResendForm({ email: initial = '' }: ResendFormProps) {
  const { send, remaining } = useEmailVerificationResend({ client: useAuthClient() });
  const [email, setEmail] = useState(initial);
  const [sent, setSent] = useState(false);
  const { busy, problem, submit } = useSubmission(explainMail);
  return (
    <>
      <AccountForm
        action={remaining > 0 ? `Send again in ${String(remaining)} s` : 'Send a new link'}
        busy={busy}
        disabled={remaining > 0}
        problem={problem}
        onSubmit={() => {
          void submit(async () => {
            setSent(false);
            const outcome = await send(email.trim());
            if (outcome?.ok === false) {
              return outcome.message;
            }
            setSent(outcome !== null);
            return null;
          });
        }}
      >
        <AccountField label="Email" kind="email" value={email} onChange={setEmail} />
      </AccountForm>
      {sent ? <p role="status">{LINK_REQUESTED}</p> : null}
    </>
  );
}
