/**
 * The privacy policy, in plain language: what Waxtrail stores, which parts it
 * seals, where it runs, how long it keeps things and what can be deleted.
 */

import { ContactLink, LegalList, LegalSection } from '@webbpulse/app-shell/legal';
import { Link } from 'react-router-dom';

import { LEGAL_PARTY, TERMS_PATH } from './facts';
import { LegalDocument } from './LegalDocument';

/**
 * Renders the privacy policy.
 *
 * @returns The page.
 */
export function PrivacyPage() {
  return (
    <LegalDocument
      title="Privacy Policy"
      summary="What Waxtrail collects, why, how long it is kept, and what can be deleted."
    >
      <LegalSection heading="1. Who runs Waxtrail">
        <p>
          Waxtrail is an audit log service run by {LEGAL_PARTY}. &quot;We&quot; in this policy means{' '}
          {LEGAL_PARTY}. Questions go to <ContactLink />.
        </p>
      </LegalSection>

      <LegalSection heading="2. What we collect">
        <LegalList>
          <li>
            <strong>Account details:</strong> your email address, whether it is confirmed, and a
            hash of your password. We never store the password itself.
          </li>
          <li>
            <strong>Sign-in records:</strong> for each session, when it started, the IP addresses it
            was used from, and the type of browser and operating system. Sign-in attempts are
            recorded against the email address and the IP address, to stop password guessing.
          </li>
          <li>
            <strong>API keys and workloads:</strong> each key&apos;s label, permissions, dates and
            who created it, and the outside systems you let sign in without a key. The key itself is
            stored only as a hash.
          </li>
          <li>
            <strong>Events:</strong> what your systems send us: who did what, to what, and when,
            with any details you add.
          </li>
          <li>
            <strong>Operational logs:</strong> requests to our API, with the IP address, path,
            result and account identifier, along with error reports.
          </li>
        </LegalList>
        <p>
          We use this data to provide, secure and support Waxtrail. We do not use analytics,
          advertising or tracking tools, and we do not sell your data or share it for marketing.
        </p>
      </LegalSection>

      <LegalSection heading="3. People named in our customers' events">
        <p>
          Our customers decide which events to send and who appears in them. We hold those events
          for the customer, so if you think you appear in one, ask that customer first.
        </p>
      </LegalSection>

      <LegalSection heading="4. How events are protected">
        <p>
          Each account&apos;s events are sealed with an encryption key made for that account. The
          sealed part holds the payload, the before and after values, the context, the reason, the
          names of the actor and of anyone they worked on behalf of, the actor&apos;s source and IP
          address, and the target&apos;s label.
        </p>
        <p>
          Everything else in an event is not sealed under that key, because searching and checking
          the log depends on it. That covers the time, the action, the outcome and whether it was a
          dry run; every id and type, for the organization, the actor and its parent, anyone it
          worked on behalf of, the credential and the target; the actor&apos;s sign-in methods; the
          target&apos;s version; and the environment, correlation id and idempotency key. It is
          encrypted at rest with the rest of the database.
        </p>
      </LegalSection>

      <LegalSection heading="5. Where data lives and who else touches it">
        <p>
          Waxtrail runs on Amazon Web Services in the US West (Oregon) region. Data is encrypted in
          transit and at rest. Amazon Web Services provides the hosting, the database, file storage
          and the account emails, and delivers this site through Amazon CloudFront from locations
          around the world.
        </p>
        <p>
          We give your data to no one else, unless the law requires it. Email you send to our
          contact address is handled by the email services we use to receive it.
        </p>
      </LegalSection>

      <LegalSection heading="6. Cookies and browser storage">
        <p>
          There is no cookie banner because everything stored in your browser supports a feature you
          use:
        </p>
        <LegalList>
          <li>One cookie keeps you signed in. Scripts on the page cannot read it.</li>
          <li>
            Local storage remembers your theme, your time zone choice, whether keyboard shortcuts
            are on, and that this browser has signed in. It stays until you clear this site&apos;s
            data.
          </li>
          <li>
            An API key you sign in with is held in the page&apos;s memory only, and is gone when you
            close or reload it.
          </li>
        </LegalList>
      </LegalSection>

      <LegalSection heading="7. How long we keep it">
        <LegalList>
          <li>
            Events: for as long as Waxtrail runs. They are not removed on a schedule, and one event
            cannot be deleted alone, because each is chained to the one before it.
          </li>
          <li>
            Fingerprints that prove the log was not changed: at least a year, locked so that nobody,
            including us, can remove them sooner.
          </li>
          <li>Event exports: about a day. Export again whenever you need to.</li>
          <li>Account details: until the account is deleted.</li>
          <li>
            API key and workload records: for as long as Waxtrail runs, because events refer to
            them. Creating or revoking one is recorded as an event too.
          </li>
          <li>Sessions: up to 90 days after you sign in.</li>
          <li>Sign-in attempts: 30 days.</li>
          <li>Operational logs: up to 30 days.</li>
          <li>Database backups: up to 35 days.</li>
        </LegalList>
      </LegalSection>

      <LegalSection heading="8. Deleting your data">
        <p>
          Email <ContactLink /> from the address on the account to have it deleted. That removes
          your email address, password and sessions. Sign-in attempts and backups go as they age
          out. Your events stay, along with the random id your account had, and so do your API keys:
          revoke those first, or ask us to.
        </p>
        <p>
          You can also ask us to destroy your account&apos;s encryption key. The sealed part of
          every event then becomes unreadable to everyone, including us, and this cannot be undone
          once the backups have aged out. The part that is not sealed stays, so that the log still
          shows that something was recorded.
        </p>
      </LegalSection>

      <LegalSection heading="9. Your rights">
        <p>
          You can ask for a copy of your data, a correction, or deletion at any time, wherever you
          live. Email <ContactLink /> and expect a reply within 30 days.
        </p>
      </LegalSection>

      <LegalSection heading="10. Children">
        <p>
          Waxtrail is not meant for anyone under 16, and we do not knowingly collect account data
          from them.
        </p>
      </LegalSection>

      <LegalSection heading="11. Security">
        <p>
          If you find a security issue, please report it privately to <ContactLink /> with enough
          detail to reproduce it, and give us a reasonable chance to fix it before sharing it.
          Please do not access other people&apos;s data or disrupt the service while testing.
        </p>
      </LegalSection>

      <LegalSection heading="12. Changes">
        <p>
          When this policy changes, the effective date above changes with it. See also the{' '}
          <Link to={TERMS_PATH}>Terms of Service</Link>.
        </p>
      </LegalSection>
    </LegalDocument>
  );
}
