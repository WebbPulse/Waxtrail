import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { StrictMode } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ACCOUNT_STORAGE_KEY } from './account/client';
import { App } from './App';
import { createSampleFetch, SAMPLE_ORGANIZATION } from './fixtures/sample-api';
import { SAMPLE_PASSWORD, type SampleAccountOptions } from './fixtures/sample-accounts';

type Fetch = typeof globalThis.fetch;

const EMAIL = 'ada@example.com';
const EVENTS = `/organizations/${SAMPLE_ORGANIZATION}/events`;

/** Shows the router's address. */
function Address() {
  const { pathname, search } = useLocation();
  return <p data-testid="address">{`${pathname}${search}`}</p>;
}

/**
 * Renders the console over the sample accounts.
 *
 * @param path - The address to open.
 * @param account - What the accounts start with.
 * @param wrap - Wraps the sample API, to answer some requests differently.
 * @returns The transport, to read the requests from.
 */
function openConsole(
  path = '/',
  account: SampleAccountOptions = {},
  wrap: (sample: Fetch) => Fetch = (it) => it,
) {
  const fetch = vi.fn(wrap(createSampleFetch({ total: 20, apiKey: 'wax_test_key', account })));
  render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <App apiBaseUrl="http://api.test" fetch={fetch} />
        <Address />
      </MemoryRouter>
    </StrictMode>,
  );
  return fetch;
}

/**
 * Types into a field.
 *
 * @param label - The field's label.
 * @param value - The text.
 */
function type(label: RegExp, value: string): void {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

/**
 * Clicks a button.
 *
 * @param name - The button's name.
 */
function click(name: string): void {
  fireEvent.click(screen.getByRole('button', { name }));
}

/**
 * Submits the account form of the sign-in page.
 *
 * @param password - The password.
 */
function signIn(password = SAMPLE_PASSWORD): void {
  type(/^Email/, EMAIL);
  type(/^Password/, password);
  click('Sign in');
}

/**
 * Lists the requests to one route.
 *
 * @param fetch - The transport.
 * @param path - The route's path.
 * @returns The requests.
 */
function requestsTo(fetch: ReturnType<typeof openConsole>, path: string): Request[] {
  return fetch.mock.calls
    .map(([input, init]) => new Request(input, init))
    .filter((request) => new URL(request.url).pathname === path);
}

/** Reads the router's address. */
function address(): string {
  return screen.getByTestId('address').textContent;
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('signing in with an account', () => {
  it('opens the page that was asked for and keeps no token or password', async () => {
    const fetch = openConsole(EVENTS);
    signIn();
    expect(await screen.findByRole('button', { name: EMAIL })).toBeTruthy();
    expect(address()).toContain(EVENTS);
    const stored = JSON.stringify([{ ...localStorage }, { ...sessionStorage }]);
    expect(stored).not.toContain('sample-access-token');
    expect(stored).not.toContain(SAMPLE_PASSWORD);
    expect(stored).not.toContain(EMAIL);
    expect(requestsTo(fetch, '/v1/me')[0]?.headers.get('authorization')).toBe(
      'Bearer sample-access-token',
    );
  });

  it('words every refusal the same way', async () => {
    openConsole();
    signIn('wrong');
    expect((await screen.findByRole('alert')).textContent).toMatch(/^Sign-in failed\./);
  });

  it('asks nothing of the API before anyone signs in', () => {
    expect(openConsole().mock.calls).toHaveLength(0);
  });

  it('lets an account create an ingest key it does not hold itself', async () => {
    const fetch = vi.fn(createSampleFetch({ total: 0, apiKey: 'wax_test_key' }));
    render(
      <MemoryRouter>
        <App apiBaseUrl="http://api.test" fetch={fetch} />
      </MemoryRouter>,
    );
    signIn();
    expect(await screen.findByRole('button', { name: /ingest key/ })).toBeTruthy();
  });

  it('says why an account without a tenant cannot be opened, and signs it out', async () => {
    openConsole('/', { tenant: false });
    signIn();
    expect((await screen.findByRole('alert')).textContent).toMatch(/do not belong to an active/);
    click('Sign out');
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeTruthy();
    expect(localStorage.getItem(ACCOUNT_STORAGE_KEY)).toBeNull();
  });
});

describe('keeping the session', () => {
  beforeEach(() => {
    localStorage.setItem(ACCOUNT_STORAGE_KEY, 'signed-in');
  });

  it('restores it on reload without showing the sign-in form', async () => {
    const fetch = openConsole(EVENTS, { signedIn: true });
    expect(screen.getByRole('status').textContent).toBe('Opening your account…');
    expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();
    expect(await screen.findByRole('button', { name: 'Your account' })).toBeTruthy();
    expect(requestsTo(fetch, '/v1/identity/refresh')).toHaveLength(1);
  });

  it('returns to sign-in on the same page when the session is over', async () => {
    openConsole(EVENTS);
    expect(await screen.findByText(/^Your session has ended/)).toBeTruthy();
    expect(address()).toBe(EVENTS);
    signIn();
    expect(await screen.findByRole('button', { name: EMAIL })).toBeTruthy();
    expect(address()).toContain(EVENTS);
  });

  it('refreshes silently when the API stops taking the token', async () => {
    let refreshes = 0;
    const fetch = openConsole(EVENTS, { signedIn: true }, (sample) => (input, init) => {
      const { pathname } = new URL(new Request(input, init).url);
      refreshes += pathname === '/v1/identity/refresh' ? 1 : 0;
      if (pathname === '/v1/events' && refreshes < 2) {
        return Promise.resolve(Response.json({ message: 'Expired.' }, { status: 401 }));
      }
      return sample(input, init);
    });
    await waitFor(() => {
      expect(requestsTo(fetch, '/v1/identity/refresh')).toHaveLength(2);
    });
    expect(await screen.findByRole('button', { name: 'Your account' })).toBeTruthy();
  });

  it('ends on the same page when the refresh is refused too', async () => {
    let over = false;
    openConsole(EVENTS, { signedIn: true }, (sample) => (input, init) => {
      const { pathname } = new URL(new Request(input, init).url);
      over ||= pathname === '/v1/events';
      return over
        ? Promise.resolve(Response.json({ message: 'Expired.' }, { status: 401 }))
        : sample(input, init);
    });
    expect(await screen.findByText(/^Your session has ended/)).toBeTruthy();
    expect(address()).toContain(EVENTS);
    expect(localStorage.getItem(ACCOUNT_STORAGE_KEY)).toBeNull();
  });

  it('keeps the session when the API cannot be reached, and tries again', async () => {
    let down = true;
    openConsole(
      EVENTS,
      { signedIn: true },
      (sample) => (input, init) =>
        down ? Promise.reject(new TypeError('Failed to fetch')) : sample(input, init),
    );
    await screen.findByRole('heading', { name: 'Your account could not be opened' });
    expect(localStorage.getItem(ACCOUNT_STORAGE_KEY)).toBe('signed-in');
    down = false;
    click('Try again');
    expect(await screen.findByRole('button', { name: 'Your account' })).toBeTruthy();
  });

  it('signs out here and at the API, without calling it an ended session', async () => {
    const fetch = openConsole(EVENTS, { signedIn: true });
    fireEvent.keyDown(await screen.findByRole('button', { name: 'Your account' }), {
      key: 'Enter',
    });
    fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeTruthy();
    await waitFor(() => {
      expect(requestsTo(fetch, '/v1/identity/logout')).toHaveLength(1);
    });
    expect(screen.queryByText(/^Your session has ended/)).toBeNull();
    expect(localStorage.getItem(ACCOUNT_STORAGE_KEY)).toBeNull();
  });
});

describe('creating an account', () => {
  it('asks to check the email, whether or not the address is taken', async () => {
    const fetch = openConsole();
    fireEvent.click(screen.getByRole('link', { name: 'Create an account' }));
    type(/^Email/, EMAIL);
    type(/^Password/, SAMPLE_PASSWORD);
    click('Create account');
    expect(await screen.findByRole('heading', { name: 'Check your email' })).toBeTruthy();
    click('Send a new link');
    expect(await screen.findByText(/^If that address has an account/)).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /^Send again in/ }).disabled).toBe(
      true,
    );
    const [request] = requestsTo(fetch, '/v1/identity/verify-email');
    expect(request?.method).toBe('POST');
  });

  it('says when new accounts are not open', async () => {
    openConsole('/register', { registrationOpen: false });
    type(/^Email/, EMAIL);
    type(/^Password/, SAMPLE_PASSWORD);
    click('Create account');
    expect((await screen.findByRole('alert')).textContent).toBe('New accounts are not open yet.');
  });
});

describe('mailed links', () => {
  it('confirms an address once, with the token out of the address bar', async () => {
    const fetch = openConsole('/verify-email?token=good');
    expect(address()).toBe('/verify-email');
    expect(await screen.findByText(/^Your address is confirmed/)).toBeTruthy();
    expect(requestsTo(fetch, '/v1/identity/verify-email/confirm')).toHaveLength(1);
  });

  it.each(['/verify-email', '/verify-email?token=expired'])(
    'offers a new link for %s',
    async (path) => {
      openConsole(path);
      expect(await screen.findByRole('alert')).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Send a new link' })).toBeTruthy();
    },
  );

  it('sets a new password only when both match', async () => {
    const fetch = openConsole('/reset-password?token=good');
    expect(address()).toBe('/reset-password');
    type(/^New password/, SAMPLE_PASSWORD);
    type(/^Repeat/, 'something-else');
    click('Save password');
    expect((await screen.findByRole('alert')).textContent).toBe('The two passwords do not match.');
    expect(requestsTo(fetch, '/v1/identity/reset/confirm')).toHaveLength(0);
    type(/^Repeat/, SAMPLE_PASSWORD);
    click('Save password');
    expect(await screen.findByText(/^Your new password is saved/)).toBeTruthy();
    expect(requestsTo(fetch, '/v1/identity/reset/confirm')).toHaveLength(1);
  });

  it('asks for the whole link when the reset token is missing', () => {
    openConsole('/reset-password');
    expect(screen.getByRole('link', { name: 'ask for a new one' })).toBeTruthy();
  });

  it('answers a reset request the same for every address', async () => {
    openConsole('/forgot-password');
    type(/^Email/, EMAIL);
    click('Send a reset link');
    expect((await screen.findByRole('status')).textContent).toMatch(/^If that address has/);
  });

  it('says when the API sends no account mail', async () => {
    openConsole('/forgot-password', { mail: false });
    type(/^Email/, EMAIL);
    await act(async () => {
      click('Send a reset link');
      await Promise.resolve();
    });
    expect((await screen.findByRole('alert')).textContent).toMatch(/cannot send account email/);
  });
});
