/**
 * The console's footer: who runs Waxtrail, and the way to its legal pages.
 */

import { ContactLink, LegalFooter } from '@webbpulse/app-shell/legal';
import { Link } from 'react-router-dom';

import { LEGAL_CONTACT_EMAIL, LEGAL_PARTY, PRIVACY_PATH, TERMS_PATH } from './facts';

/** The footer's links, in order. */
const LINKS = [
  { href: TERMS_PATH, label: 'Terms' },
  { href: PRIVACY_PATH, label: 'Privacy' },
];

/**
 * Renders the footer.
 *
 * @returns The footer.
 */
export function LegalLinks() {
  return (
    <LegalFooter
      links={LINKS}
      classNames={{ footer: 'wt-footer' }}
      renderLink={({ href, label }) => <Link to={href}>{label}</Link>}
    >
      <p>
        Waxtrail is run by {LEGAL_PARTY}. <ContactLink email={LEGAL_CONTACT_EMAIL} />
      </p>
    </LegalFooter>
  );
}
