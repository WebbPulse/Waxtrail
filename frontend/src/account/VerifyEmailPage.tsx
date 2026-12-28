/**
 * Where the mailed confirmation link lands.
 */

import { useAuthClient, useEmailVerificationLink } from '@webbpulse/auth/react';
import { Link, Navigate } from 'react-router-dom';

import type { SignInNotice } from './client';
import { UNREACHABLE } from './messages';
import { ResendForm } from './ResendForm';
import { useMailedLink } from './useMailedLink';

/**
 * Spends the link once, then leads to sign-in or offers a new link.
 *
 * @returns The page.
 */
export function VerifyEmailPage() {
  const url = useMailedLink();
  const state = useEmailVerificationLink({ client: useAuthClient(), url });
  if (state.kind === 'confirming') {
    return (
      <p className="wt-missing" role="status">
        Confirming your address…
      </p>
    );
  }
  if (state.kind === 'confirmed') {
    return <Navigate to="/" replace state={{ notice: 'verified' satisfies SignInNotice }} />;
  }
  return (
    <section className="wt-sign-in">
      <h2>Your address is not confirmed</h2>
      <p role="alert">
        {state.kind === 'refused'
          ? state.message
          : state.kind === 'failed'
            ? UNREACHABLE
            : 'This link is incomplete. Open the whole link from the email.'}
      </p>
      <ResendForm />
      <p>
        <Link to="/">Go to sign-in</Link>
      </p>
    </section>
  );
}
