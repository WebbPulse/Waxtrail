/**
 * Choosing an organization, and opening the one an address names.
 */

import { Button, ComboboxList, CopyButton, EmptyState } from '@webbpulse/ui';
import { useState } from 'react';
import { Link, Navigate, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom';

import { explain } from '../api/errors';
import { OrganizationContext, useSession } from '../session';
import { canManageKeys, canReadEvents, eventsPath, KEYS_PATH } from './organizations';

/**
 * Builds a command that sends a first event. The key stays a shell variable, so
 * the command is safe to share.
 *
 * @param origin - The API's origin.
 * @returns The command.
 */
function firstEventCommand(origin: string): string {
  const event = {
    organization_id: 'my-organization',
    action: 'invoice.approved',
    occurred_at: '$(date -u +%Y-%m-%dT%H:%M:%SZ)',
    actor: { id: 'user-1', name: 'Ada' },
  };
  return [
    `curl ${origin}/v1/events \\`,
    '  -H "Authorization: Bearer $WAXTRAIL_API_KEY" \\',
    "  -H 'Content-Type: application/json' \\",
    `  -d @- <<EOF\n${JSON.stringify({ events: [event] }, null, 2)}\nEOF`,
  ].join('\n');
}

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
  const { identity } = useSession();
  return (
    <EmptyState
      title="This key cannot read events"
      message="Reading events needs a key with events:read. Sign out, then open the console with one."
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
 * Opens the key's only organization, or offers a choice of several.
 *
 * @returns The page.
 */
export function OrganizationsPage() {
  const { identity } = useSession();
  const { search } = useLocation();
  const [only, ...others] = identity.organizations;
  if (!canReadEvents(identity)) {
    return <NoReadScope />;
  }
  if (only !== undefined && others.length === 0) {
    return <Navigate to={{ pathname: eventsPath(only), search }} replace />;
  }
  if (only !== undefined) {
    return (
      <section className="wt-organizations">
        <h2>Choose an organization</h2>
        <OrganizationList search={search} />
      </section>
    );
  }
  const command = firstEventCommand(window.location.origin);
  return (
    <section className="wt-organizations">
      <h2>No events yet</h2>
      <p>
        An organization appears here once it has an event. Send the first one with a key that holds{' '}
        <code>events:write</code>:
      </p>
      <pre tabIndex={0} aria-label="Command that sends an event">
        {command}
      </pre>
      <div className="wt-organizations-actions">
        <CopyButton value={command} label="Copy command" variant="outline" />
        <CheckAgain />
      </div>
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
  const { identity } = useSession();
  const { organizationId = '' } = useParams();
  if (!canReadEvents(identity)) {
    return <NoReadScope />;
  }
  if (!identity.organizations.includes(organizationId)) {
    return (
      <section className="wt-organizations">
        <h2>This key cannot open that organization</h2>
        <p>
          <code>{organizationId}</code> has no events, or it belongs to another account. Check the
          link, or sign in with a key for that account.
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
