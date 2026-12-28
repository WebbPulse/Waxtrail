import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import { createSampleFetch, SAMPLE_ORGANIZATION } from './fixtures/sample-api';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/** Each legal page's path, heading and link in the footer. */
const PAGES = [
  ['/terms', 'Terms of Service', 'Terms'],
  ['/privacy', 'Privacy Policy', 'Privacy'],
] as const;

/** Anything that names a person, or claims the business is a company. */
const NOT_THE_OPERATOR =
  /tyler|doing business as|an individual|founder|\bLLC\b|\bInc\b|registered/i;

/**
 * Opens the console without signing in.
 *
 * @param path - The address to open.
 */
function open(path: string): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <App
        apiBaseUrl="http://api.test"
        fetch={vi.fn(createSampleFetch({ total: 3, apiKey: API_KEY }))}
      />
    </MemoryRouter>,
  );
}

/** Signs in with the sample key. */
async function signIn(): Promise<void> {
  fireEvent.change(await screen.findByLabelText(/API key/), { target: { value: API_KEY } });
  fireEvent.click(screen.getByRole('button', { name: 'Open' }));
  await screen.findByRole('link', { name: 'Events' });
}

afterEach(() => {
  cleanup();
});

describe.each(PAGES)('%s', (path, title, link) => {
  it('opens without signing in, dated and with a way to write to us', () => {
    open(path);
    const page = screen.getByRole('article');
    expect(within(page).getByRole('heading', { name: title })).toBeTruthy();
    expect(page.querySelector('time')?.dateTime).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    const [contact] = within(page).getAllByRole('link', { name: 'support@waxtrail.dev' });
    expect(contact?.getAttribute('href')).toBe('mailto:support@waxtrail.dev');
  });

  it('names WebbPulse and no individual, in the page and the footer', () => {
    open(path);
    const page = screen.getByRole('article');
    const footer = screen.getByRole('contentinfo');
    expect(page.textContent).toContain('run by WebbPulse.');
    expect(footer.textContent).toContain('Waxtrail is run by WebbPulse.');
    for (const region of [page, footer]) {
      expect(region.innerHTML).not.toMatch(NOT_THE_OPERATOR);
    }
  });

  it('names itself in the browser tab only while it is open', () => {
    document.title = 'Waxtrail';
    open(path);
    expect(document.title).toBe(`${title} | Waxtrail`);
    cleanup();
    expect(document.title).toBe('Waxtrail');
  });

  it('is linked from sign-in and from sign-up', async () => {
    open('/');
    const footer = within(await screen.findByRole('contentinfo'));
    fireEvent.click(footer.getByRole('link', { name: link }));
    expect(screen.getByRole('heading', { name: title })).toBeTruthy();
    cleanup();

    open('/register');
    fireEvent.click(await screen.findByRole('link', { name: title }));
    expect(screen.getByRole('article')).toBeTruthy();
  });
});

describe('the privacy policy', () => {
  it('says that everything it does not list as sealed is not sealed', () => {
    open('/privacy');
    const text = screen.getByRole('article').textContent;
    expect(text).toContain('Everything else in an event is not sealed');
    for (const field of ['outcome', 'sign-in methods', 'correlation id', 'idempotency key']) {
      expect(text).toContain(field);
    }
  });
});

describe('the footer', () => {
  it('shows on the keys page and leaves the list of events alone', async () => {
    open(`/organizations/${SAMPLE_ORGANIZATION}/events`);
    await signIn();
    expect(screen.queryByRole('contentinfo')).toBeNull();
    fireEvent.click(screen.getByRole('link', { name: 'Keys' }));
    expect(screen.getByRole('contentinfo')).toBeTruthy();
  });
});
