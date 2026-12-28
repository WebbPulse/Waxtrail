/**
 * Creates an account.
 */

import { useAuthClient } from '@webbpulse/auth/react';
import { useState } from 'react';
import { Link } from 'react-router-dom';

import { AccountField, AccountForm } from './AccountForm';
import { explainAccount, needsConfirmation } from './messages';
import { ResendForm } from './ResendForm';
import { useSubmission } from './useSubmission';
import { PRIVACY_PATH, TERMS_PATH } from '../legal/facts';

/** Props of {@link SignUpPage}. */
export interface SignUpPageProps {
  /** Opens the new account when the API signs it in at once. */
  onSignedIn: (email: string) => Promise<void>;
}

/**
 * Asks for an address and a password, then for the mailed link to be opened.
 * What it shows next is the same whether or not the address had an account.
 *
 * @param props - The handler for an account that is signed in at once.
 * @returns The page.
 */
export function SignUpPage({ onSignedIn }: SignUpPageProps) {
  const auth = useAuthClient();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [mailed, setMailed] = useState(false);
  const { busy, problem, submit } = useSubmission(explainAccount);

  /**
   * Creates the account.
   *
   * @returns Null, since a refusal is thrown.
   */
  async function register(): Promise<null> {
    const address = email.trim();
    try {
      const outcome = await auth.signUp({ email: address, password });
      if (outcome.signedIn) {
        await onSignedIn(address);
        return null;
      }
    } catch (error) {
      if (!needsConfirmation(error)) {
        throw error;
      }
    }
    setPassword('');
    setMailed(true);
    return null;
  }

  if (mailed) {
    return (
      <section className="wt-sign-in">
        <h2>Check your email</h2>
        <p role="status">
          Open the link sent to {email.trim()} to confirm your address, then sign in. It can take a
          minute to arrive.
        </p>
        <ResendForm email={email.trim()} />
        <p>
          <Link to="/">Go to sign-in</Link>
        </p>
      </section>
    );
  }
  return (
    <section className="wt-sign-in">
      <h2>Create an account</h2>
      <AccountForm
        action="Create account"
        busy={busy}
        problem={problem}
        onSubmit={() => {
          void submit(register);
        }}
      >
        <AccountField label="Email" kind="email" value={email} onChange={setEmail} />
        <AccountField
          label="Password"
          kind="new-password"
          hint="At least 8 characters."
          value={password}
          onChange={setPassword}
        />
      </AccountForm>
      <p>
        By creating an account you agree to the <Link to={TERMS_PATH}>Terms of Service</Link>. The{' '}
        <Link to={PRIVACY_PATH}>Privacy Policy</Link> says what we keep.
      </p>
      <p>
        Have an account? <Link to="/">Sign in</Link>
      </p>
    </section>
  );
}
