/**
 * The terms of service, in plain language.
 */

import { ContactLink, LegalList, LegalSection } from '@webbpulse/app-shell/legal';
import { Link } from 'react-router-dom';

import { LEGAL_GOVERNING_STATE, LEGAL_PARTY, PRIVACY_PATH } from './facts';
import { LegalDocument } from './LegalDocument';

/**
 * Renders the terms of service.
 *
 * @returns The page.
 */
export function TermsPage() {
  return (
    <LegalDocument title="Terms of Service" summary="The rules for using Waxtrail.">
      <LegalSection heading="1. Who we are">
        <p>
          Waxtrail is run by {LEGAL_PARTY}. These terms are an agreement between you and{' '}
          {LEGAL_PARTY}, called &quot;we&quot; here. By creating an account or using Waxtrail you
          agree to them. If you use Waxtrail for an employer or client, you confirm that you may
          agree on their behalf. Questions go to <ContactLink />.
        </p>
      </LegalSection>

      <LegalSection heading="2. The service is in development">
        <p>
          Waxtrail is under active development. Features change, things break, and the service may
          be unavailable at times. It is offered as is, without any warranty, and there is no
          service level commitment. If you must keep a record by law or contract, keep your own copy
          of it as well.
        </p>
      </LegalSection>

      <LegalSection heading="3. Your account">
        <LegalList>
          <li>You must be at least 16 to use Waxtrail.</li>
          <li>
            Give a real email address, and keep your password and API keys to yourself. You are
            responsible for what is done with them.
          </li>
          <li>
            If you think someone else has a key, revoke it. If you think someone else has your
            account, tell us at <ContactLink />.
          </li>
        </LegalList>
      </LegalSection>

      <LegalSection heading="4. Your events">
        <p>
          You own the events you send. You give us permission only to store, process and return
          them, which is what running the service takes.
        </p>
        <p>
          Waxtrail is an audit log: an event cannot be edited or deleted one at a time after it is
          accepted. Think about what you put in one. You are responsible for having the right to
          send us personal data about the people your events describe. Do not send passwords, keys,
          card numbers, health records or other sensitive personal data. Use an identifier that
          means nothing by itself, not a name or an email address, for an actor or a target: the{' '}
          <Link to={PRIVACY_PATH}>Privacy Policy</Link> explains which parts of an event can never
          be made unreadable.
        </p>
      </LegalSection>

      <LegalSection heading="5. Acceptable use">
        <p>Do not use Waxtrail to:</p>
        <LegalList>
          <li>break the law or infringe someone else&apos;s rights;</li>
          <li>store or distribute malware;</li>
          <li>
            probe, overload or get around the limits and security of the service, other than
            reporting a vulnerability as the privacy policy describes;
          </li>
          <li>reach events or accounts that are not yours.</li>
        </LegalList>
        <p>We may suspend or close an account that does, and we will tell you why when we can.</p>
      </LegalSection>

      <LegalSection heading="6. Payment">
        <p>
          Waxtrail does not take payments today. If that changes, you will see the price before you
          agree to pay it, and nothing you already use will be charged for without your agreement.
        </p>
      </LegalSection>

      <LegalSection heading="7. Ending your use">
        <p>
          You can stop using Waxtrail at any time and ask us to close your account, as the{' '}
          <Link to={PRIVACY_PATH}>Privacy Policy</Link> explains. Export any events you want to keep
          first. We may wind the service down; if we do, we will give reasonable notice before it
          closes.
        </p>
      </LegalSection>

      <LegalSection heading="8. Limits on liability">
        <p>
          To the extent the law allows, we are not liable for indirect or consequential losses, or
          for lost data, profits or business, arising from your use of the service.
        </p>
      </LegalSection>

      <LegalSection heading="9. Governing law">
        <p>
          These terms are governed by the laws of the State of {LEGAL_GOVERNING_STATE}, United
          States.
        </p>
      </LegalSection>

      <LegalSection heading="10. Changes">
        <p>
          When these terms change, the effective date above changes with them. Using Waxtrail after
          a change means you accept the new terms.
        </p>
      </LegalSection>
    </LegalDocument>
  );
}
