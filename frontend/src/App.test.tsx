import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { waitForListEndTrigger } from '@webbpulse/api-client/testing';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import {
  createSampleFetch,
  SAMPLE_ORGANIZATION,
  type SampleApiOptions,
} from './fixtures/sample-api';
import { formatZone } from './viewer/format';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

type Fetch = typeof globalThis.fetch;

/** What to open the console with. */
interface Opening {
  /** What the sample API holds. */
  api?: SampleApiOptions;
  /** The address to open. */
  path?: string;
  /** The key to type. */
  apiKey?: string;
  /** Wraps the sample API, to answer some requests differently. */
  wrap?: (sample: Fetch) => Fetch;
}

/**
 * Renders the console and submits the sign-in form.
 *
 * @param opening - What to open it with.
 * @returns The transport, to read the requests from.
 */
function openConsole({ api, path = '/', apiKey = API_KEY, wrap = (it) => it }: Opening = {}) {
  const fetch = vi.fn(wrap(createSampleFetch({ total: 120, apiKey: API_KEY, ...api })));
  render(
    <MemoryRouter initialEntries={[path]}>
      <App apiBaseUrl="http://api.test" fetch={fetch} />
    </MemoryRouter>,
  );
  type(/API key/, apiKey);
  type(/Organization ID/, SAMPLE_ORGANIZATION);
  click('Open');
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

/** Opens the newest event and returns its panel. */
async function openNewest(): Promise<HTMLElement> {
  const [newest] = await screen.findAllByRole('listitem');
  fireEvent.click(within(newest!).getByRole('button'));
  return screen.getByRole('complementary', { name: 'Open event' });
}

/**
 * Builds a wrapper that answers some verify requests itself.
 *
 * @param answer - Returns the answer, or null to let the sample API answer.
 * @returns The wrapper.
 */
function onVerify(answer: (query: URLSearchParams) => Promise<Response> | null) {
  return (sample: Fetch): Fetch =>
    (input, init) => {
      const url = new URL(new Request(input, init).url);
      const own = url.pathname === '/v1/verify' ? answer(url.searchParams) : null;
      return own ?? sample(input, init);
    };
}

/** Every element the page paints as passed. */
function passedMarks(): NodeListOf<Element> {
  return document.querySelectorAll("[data-result='passed']");
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('sign-in', () => {
  it('refuses a key the API does not accept', async () => {
    openConsole({ apiKey: 'wax_wrong' });
    await screen.findByText(/That API key was not accepted/);
    expect(screen.queryByRole('heading', { name: 'Events' })).toBeNull();
  });

  it('forgets the session on sign-out', async () => {
    openConsole();
    await screen.findAllByText('120');
    click('Sign out');
    expect(screen.getByLabelText<HTMLInputElement>(/API key/).value).toBe('');
    expect(screen.queryByRole('heading', { name: 'Events' })).toBeNull();
  });

  it('keeps the key out of addresses, storage, logs, the page and error text', async () => {
    const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map((level) =>
      vi.spyOn(console, level),
    );
    const store = vi.spyOn(Storage.prototype, 'setItem');
    const fetch = openConsole({
      wrap: onVerify((query) =>
        query.get('to_seq') === '1'
          ? null
          : Promise.resolve(Response.json({ detail: 'Refused.' }, { status: 403 })),
      ),
    });
    await openNewest();
    await screen.findByText('Not checked');
    for (const [input, init] of fetch.mock.calls) {
      const request = new Request(input, init);
      expect(request.url).not.toContain(API_KEY);
      expect(request.headers.get('authorization')).toBe(`Bearer ${API_KEY}`);
    }
    expect(JSON.stringify(logs.flatMap((log) => log.mock.calls))).not.toContain(API_KEY);
    expect(JSON.stringify(store.mock.calls)).not.toContain(API_KEY);
    expect(JSON.stringify([{ ...localStorage }, { ...sessionStorage }])).not.toContain(API_KEY);
    expect(document.cookie).not.toContain(API_KEY);
    expect(window.location.href).not.toContain(API_KEY);
    expect(document.documentElement.outerHTML).not.toContain(API_KEY);
  });
});

describe('events', () => {
  it('shows the real total, the time zone, and older events at the end of the list', async () => {
    let reachEnd: () => void = () => undefined;
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(callback: IntersectionObserverCallback) {
          reachEnd = () => {
            callback(
              [{ isIntersecting: true } as IntersectionObserverEntry],
              this as unknown as IntersectionObserver,
            );
          };
        }
        observe(): void {}
        unobserve(): void {}
        disconnect(): void {}
      },
    );
    openConsole();
    await screen.findAllByText('120');
    await waitFor(() => {
      expect(screen.getAllByRole('listitem')).toHaveLength(50);
    });
    expect(screen.getAllByText(/^Times in \S+/).length).toBeGreaterThan(0);
    await waitForListEndTrigger();
    act(() => {
      reachEnd();
    });
    await waitFor(() => {
      expect(screen.getAllByRole('listitem')).toHaveLength(100);
    });
  });

  it('filters by action and marks the gaps in the chain', async () => {
    const fetch = openConsole({ api: { total: 20 } });
    fireEvent.click(await screen.findByText('Filters'));
    type(/^Action/, 'issue.created');
    click('Apply filters');
    await screen.findByText(/matching events?\.$/);
    const urls = fetch.mock.calls.map(([input, init]) => new Request(input, init).url);
    expect(urls.some((url) => url.includes('action=issue.created'))).toBe(true);
    expect(screen.getAllByRole('listitem')[0]?.dataset['link']).toBe('gap');
  });

  it('names the time zone the range is read in', async () => {
    openConsole({ api: { total: 5 } });
    fireEvent.click(await screen.findByText('Filters'));
    type(/^From/, '2026-01-15T09:00');
    const zone = formatZone('2026-01-15T09:00');
    expect(zone).not.toBe('');
    expect(screen.getByLabelText(/^From/).getAttribute('aria-describedby')).toBeTruthy();
    expect(screen.getAllByText(`In ${zone}`).length).toBeGreaterThan(0);
  });

  it('asks for a target type before filtering by target ID', async () => {
    openConsole({ api: { total: 5 } });
    fireEvent.click(await screen.findByText('Filters'));
    type(/^Target ID/, 'iss_1');
    click('Apply filters');
    expect(screen.getByText('Add the target type to filter by target ID.')).toBeTruthy();
  });

  it('says so when the organization has no events', async () => {
    openConsole({ api: { total: 0 } });
    await screen.findByText('No events yet');
    expect(passedMarks()).toHaveLength(0);
  });

  it('says so when a linked event is not in the list', async () => {
    openConsole({ api: { total: 9 }, path: '/events?event=700' });
    await screen.findByText('Event 700 is not in this list');
  });
});

describe('checking one event', () => {
  it('shows nothing as passed until the server has answered', async () => {
    let answer: () => void = () => undefined;
    const sample = createSampleFetch({ total: 9 });
    openConsole({
      api: { total: 9 },
      wrap: onVerify((query) =>
        query.get('from_seq') === '1'
          ? null
          : new Promise((resolve) => {
              answer = () => {
                resolve(sample(`http://api.test/v1/verify?${query.toString()}`));
              };
            }),
      ),
    });
    const panel = await openNewest();
    expect(passedMarks()).toHaveLength(0);
    act(() => {
      answer();
    });
    await within(panel).findByText('Hash check passed');
    expect(
      within(panel).getByText(
        "The Waxtrail server recomputed this event's hash from the stored record. It matches, and so does its link to event 8.",
      ),
    ).toBeTruthy();
  });

  it('reports a failed check', async () => {
    openConsole({ api: { total: 9, brokenAt: 9 } });
    const panel = await openNewest();
    await within(panel).findByText('Hash check failed');
    expect(within(panel).getByText(/the stored event does not match its hash/)).toBeTruthy();
    expect(passedMarks()).toHaveLength(0);
  });

  it('reports a check that could not run, and runs it on retry', async () => {
    let refuse = true;
    openConsole({
      api: { total: 9 },
      wrap: onVerify((query) =>
        refuse && query.get('from_seq') !== '1'
          ? Promise.resolve(Response.json({ detail: 'This key cannot verify.' }, { status: 403 }))
          : null,
      ),
    });
    const panel = await openNewest();
    await within(panel).findByText('Not checked');
    expect(within(panel).getByText('This key cannot verify.')).toBeTruthy();
    expect(passedMarks()).toHaveLength(0);
    refuse = false;
    fireEvent.click(within(panel).getByRole('button', { name: /retry|try again/i }));
    await within(panel).findByText('Hash check passed');
  });

  it('does not pass an answer that checked nothing', async () => {
    openConsole({
      api: { total: 9 },
      wrap: onVerify((query) =>
        query.get('from_seq') === '1'
          ? null
          : Promise.resolve(
              Response.json({
                ok: true,
                organization_id: SAMPLE_ORGANIZATION,
                head: { seq: 8, hash: 'a' },
                from_seq: 9,
                to_seq: 8,
                checked: 0,
              }),
            ),
      ),
    });
    const panel = await openNewest();
    await within(panel).findByText('Not checked');
    expect(passedMarks()).toHaveLength(0);
  });
});

describe('checking the whole chain', () => {
  it('shows nothing as passed before it runs, then walks every page', async () => {
    openConsole({ api: { total: 1200 } });
    await screen.findByRole('button', { name: 'Verify whole chain' });
    expect(passedMarks()).toHaveLength(0);
    click('Verify whole chain');
    await screen.findByText(
      /^Hash check passed\. The Waxtrail server recomputed events 1 to 1,200\. They match the checkpoint anchored at event 1,200/,
    );
  });

  it('names the broken event', async () => {
    openConsole({ api: { total: 1200, brokenAt: 700 } });
    await screen.findByRole('button', { name: 'Verify whole chain' });
    click('Verify whole chain');
    await screen.findByText(
      'Hash check failed at event 700: the stored event does not match its hash.',
    );
    expect(passedMarks()).toHaveLength(0);
  });

  it('does not pass when a later page cannot be checked', async () => {
    openConsole({
      api: { total: 1200 },
      wrap: onVerify((query) =>
        query.get('from_seq') === '501'
          ? Promise.resolve(Response.json({ detail: 'Refused.' }, { status: 403 }))
          : null,
      ),
    });
    await screen.findByRole('button', { name: 'Verify whole chain' });
    click('Verify whole chain');
    await screen.findByText('Not checked. Refused.');
    expect(passedMarks()).toHaveLength(0);
  });
});
