/**
 * The console's frame: the product name, the navigation and the page.
 */

import { Combobox, ThemeToggle } from '@webbpulse/ui';
import { use, useEffect, useRef, useState } from 'react';
import { Link, NavLink, Outlet, useMatch, useNavigate, useSearchParams } from 'react-router-dom';

import { KeyMenu } from './KeyMenu';
import { Logo } from './Logo';
import { ShortcutHelp } from './ShortcutHelp';
import {
  carryFilters,
  EVENTS_PATH,
  eventsPath,
  KEYS_PATH,
  ORGANIZATION_PATTERN,
} from './organizations';
import { LegalLinks } from '../legal/LegalLinks';
import { SessionContext } from '../session';
import { useShortcuts } from '../shortcuts';
import { themeStore } from '../theme-store';

/** Props of {@link Layout}. */
export interface LayoutProps {
  /** True when the console runs on made-up events rather than an API. */
  sampleData: boolean;
}

/** Props of {@link OrganizationSwitch}. */
interface OrganizationSwitchProps {
  /** The open organization. */
  organizationId: string;
  /** Every organization the key can read. */
  organizations: readonly string[];
}

/**
 * Names the open organization, and switches to another when there is one.
 *
 * @param props - The open organization and the choices.
 * @returns The name or the switch.
 */
function OrganizationSwitch({ organizationId, organizations }: OrganizationSwitchProps) {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  if (organizations.length < 2) {
    return (
      <p className="wt-org" title="Organization">
        {organizationId}
      </p>
    );
  }
  return (
    <Combobox
      label="Organizations"
      aria-label={`Organization: ${organizationId}`}
      className="wt-org"
      size="sm"
      options={organizations.map((id) => ({ value: id, label: id }))}
      value={organizationId}
      searchPlaceholder="Search organizations"
      emptyMessage="No matching organization"
      onValueChange={(id) => {
        if (id !== null && id !== organizationId) {
          void navigate({ pathname: eventsPath(id), search: carryFilters(params).toString() });
        }
      }}
    />
  );
}

/**
 * Renders the frame around the matched page. The Events link leads back to the
 * organization last open, since the keys page belongs to none. An open
 * organization has no footer, as its list of events has no end to put one at.
 *
 * @param props - Whether the events are samples.
 * @returns The frame.
 */
export function Layout({ sampleData }: LayoutProps) {
  const session = use(SessionContext);
  const named = useMatch(ORGANIZATION_PATTERN)?.params.organizationId;
  const organizations = session?.identity.organizations ?? [];
  const open = named !== undefined && organizations.includes(named) ? named : null;
  const [last, setLast] = useState<string | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const keyTrigger = useRef<HTMLButtonElement>(null);
  const fromMenu = useRef(false);
  useEffect(() => {
    if (fromMenu.current && !helpOpen) {
      fromMenu.current = false;
      keyTrigger.current?.focus();
    }
  }, [helpOpen]);
  useShortcuts({
    '?': () => {
      setHelpOpen(session !== null);
      return session !== null;
    },
  });
  if (open !== null && open !== last) {
    setLast(open);
  }
  const back = last !== null && organizations.includes(last) ? eventsPath(last) : EVENTS_PATH;
  return (
    <>
      {sampleData ? (
        <p className="wt-sample">Sample data. These events are made up for design review.</p>
      ) : null}
      <header className="wt-top">
        <h1>
          <Link to="/">
            <Logo />
          </Link>
        </h1>
        {session ? (
          <nav aria-label="Main">
            <NavLink to={back}>Events</NavLink>
            <NavLink to={KEYS_PATH}>Keys</NavLink>
          </nav>
        ) : null}
        <div className="wt-top-end">
          {open === null ? null : (
            <OrganizationSwitch organizationId={open} organizations={organizations} />
          )}
          <ThemeToggle store={themeStore} variant="ghost" />
          {session ? (
            <KeyMenu
              organizationId={open}
              triggerRef={keyTrigger}
              onShowShortcuts={() => {
                fromMenu.current = true;
                setHelpOpen(true);
              }}
            />
          ) : null}
        </div>
      </header>
      <main>
        <Outlet />
      </main>
      {open === null ? <LegalLinks /> : null}
      <ShortcutHelp
        open={helpOpen && session !== null}
        onClose={() => {
          setHelpOpen(false);
        }}
      />
    </>
  );
}
