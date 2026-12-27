/**
 * The console's frame: the product name, the navigation and the page.
 */

import { Button, ThemeToggle } from '@webbpulse/ui';
import { use } from 'react';
import { Link, NavLink, Outlet } from 'react-router-dom';

import { Logo } from './Logo';
import { SessionContext } from '../session';
import { themeStore } from '../theme-store';

/** Props of {@link Layout}. */
export interface LayoutProps {
  /** True when the console runs on made-up events rather than an API. */
  sampleData: boolean;
}

/**
 * Renders the frame around the matched page.
 *
 * @param props - Whether the events are samples.
 * @returns The frame.
 */
export function Layout({ sampleData }: LayoutProps) {
  const session = use(SessionContext);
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
            <NavLink to="/events">Events</NavLink>
            <NavLink to="/keys">Keys</NavLink>
          </nav>
        ) : null}
        <div className="wt-top-end">
          {session ? (
            <p className="wt-org" title="Organization">
              {session.organizationId}
            </p>
          ) : null}
          <ThemeToggle store={themeStore} variant="ghost" />
          {session ? (
            <Button variant="ghost" size="sm" onClick={session.signOut}>
              Sign out
            </Button>
          ) : null}
        </div>
      </header>
      <main>
        <Outlet />
      </main>
    </>
  );
}
