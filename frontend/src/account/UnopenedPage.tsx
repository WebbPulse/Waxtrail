/**
 * Shown when an account is signed in but its trail could not be opened.
 */

import { Button } from '@webbpulse/ui';

/** Props of {@link UnopenedPage}. */
export interface UnopenedPageProps {
  /** Why it could not be opened. */
  message: string;
  /** Tries again. */
  onRetry: () => void;
  /** Signs the account out. */
  onSignOut: () => void;
}

/**
 * Says why, and offers to try again or sign out.
 *
 * @param props - The reason and the handlers.
 * @returns The page.
 */
export function UnopenedPage({ message, onRetry, onSignOut }: UnopenedPageProps) {
  return (
    <section className="wt-sign-in">
      <h2>Your account could not be opened</h2>
      <p role="alert">{message}</p>
      <Button onClick={onRetry}>Try again</Button>
      <Button variant="outline" onClick={onSignOut}>
        Sign out
      </Button>
    </section>
  );
}
