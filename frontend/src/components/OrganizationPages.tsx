/**
 * Choosing an organization, and opening the one an address names.
 */

import { Button, ComboboxList, EmptyState } from '@webbpulse/ui';
import { useState } from 'react';
import { Link, Navigate, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom';

import { explain } from '../api/errors';
import { OrganizationContext, useSession } from '../session';
import { FirstEventArrival, FirstEventGuide } from './FirstEventGuide';
import {
  ACCOUNT_ORGANIZATION,
  canManageKeys,
  canReadEvents,
  eventsPath,
  KEYS_PATH,
  recordedOrganizations,
} from './organizations';

/**
 * Reads the key's organizations again, for one that is newer than the sign-in.
 *
 * @returns The button, with what went wrong if the read failed.
 */
function CheckAgain() {
  const { refreshIdentity } = useSession();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  /** Reads the list, keeping the page as it is on failure. */
  async function check(): Promise<void> {
    setBusy(true);
    setProblem(null);
    try {
      await refreshIdentity();
    } catch (error) {
      setProblem(explain(error, 'The organizations could not be loaded. Try again.'));
    }
    setBusy(false);
  }

  return (
    <>
      <Button
        variant="outline"
        loading={busy}
        onClick={() => {
          void check();
        }}
      >
        Check again
      </Button>
      {problem === null ? null : <p role="alert">{problem}</p>}
    </>
  );
}

/**
 * Says that the key cannot read events, and what it can open instead.
 *
 * @returns The message.
 */
function NoReadScope() {
  const { account, identity } = useSession();
  return (
    <EmptyState
      title={account ? 'Your account cannot read events' : 'This key cannot read events'}
      message={
        account
          ? 'Ask an owner of your organization for a role that can.'
          : 'Reading events needs a key with events:read. Sign out, then open the console with one.'
      }
      action={canManageKeys(identity) ? <Link to={KEYS_PATH}>Go to keys</Link> : undefined}
    />
  );
}

/** Props of {@link OrganizationList}. */
interface OrganizationListProps {
  /** The address's search parameters, carried to the organization picked. */
  search: string;
}

/**
 * Lists the organizations the key can read, to pick one.
 *
 * @param props - The search parameters to carry.
 * @returns The list.
 */
function OrganizationList({ search }: OrganizationListProps) {
  const { identity } = useSession();
  const navigate = useNavigate();
  return (
    <ComboboxList
      label="Organizations"
      className="wt-organization-list"
      options={identity.organizations.map((id) => ({ value: id, label: id }))}
      selected={[]}
      placeholder="Search organizations"
      emptyMessage="No matching organization"
      onSelect={(id) => {
        void navigate({ pathname: eventsPath(id), search });
      }}
    />
  );
}

/**
 * Opens the key's only organization, offers a choice of several, or leads an
 * account without any to its first event.
 *
 * @returns The page.
 */
export function OrganizationsPage() {
  const { identity } = useSession();
  const { search } = useLocation();
  const [recorded] = recordedOrganizations(identity);
  const [startedEmpty] = useState(recorded === undefined);
  const [only, ...others] = identity.organizations;
  if (!canReadEvents(identity)) {
    return <NoReadScope />;
  }
  if (recorded === undefined) {
    return (
      <FirstEventGuide hasAccountTrail={identity.organizations.includes(ACCOUNT_ORGANIZATION)} />
    );
  }
  if (startedEmpty) {
    return <FirstEventArrival organizationId={recorded} />;
  }
  if (only !== undefined && others.length === 0) {
    return <Navigate to={{ pathname: eventsPath(only), search }} replace />;
  }
  return (
    <section className="wt-organizations">
      <h2>Choose an organization</h2>
      <OrganizationList search={search} />
    </section>
  );
}

/**
 * Opens the organization the address names for the pages inside it, or says
 * that the key cannot read it. Each organization gets a fresh page.
 *
 * @returns The page inside, or the refusal.
 */
export function OrganizationPage() {
  const { account, identity } = useSession();
  const { organizationId = '' } = useParams();
  if (!canReadEvents(identity)) {
    return <NoReadScope />;
  }
  if (!identity.organizations.includes(organizationId)) {
    return (
      <section className="wt-organizations">
        <h2>{account ? 'Your account' : 'This key'} cannot open that organization</h2>
        <p>
          <code>{organizationId}</code> has no events, or it belongs to another account. Check the
          link, or sign in to that account.
        </p>
        <CheckAgain />
        {identity.organizations.length > 0 ? <OrganizationList search="" /> : null}
      </section>
    );
  }
  return (
    <OrganizationContext key={organizationId} value={organizationId}>
      <Outlet />
    </OrganizationContext>
  );
}
