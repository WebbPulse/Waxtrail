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

/** Opens the newest event and asks for its check. */
async function checkNewest(): Promise<HTMLElement> {
  const panel = await openNewest();
  fireEvent.click(within(panel).getByRole('button', { name: 'Check this event' }));
  return panel;
}

/**
 * Builds a wrapper that answers some list requests itself.
 *
 * @param answer - Returns the answer, or null to let the sample API answer.
 * @returns The wrapper.
 */
function onList(answer: (query: URLSearchParams) => Response | null) {
  return (sample: Fetch): Fetch =>
    async (input, init) => {
      const url = new URL(new Request(input, init).url);
      const own = url.pathname === '/v1/events' ? answer(url.searchParams) : null;
      return own ?? sample(input, init);
    };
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

/**
 * Stands in for the browser's scroll observer.
 *
 * @returns A function that scrolls to the end of the list.
 */
function watchListEnd(): () => void {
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
  return () => {
    reachEnd();
  };
}

/** Every element the page paints as passed, wax seals included. */
function passedMarks(): NodeListOf<Element> {
  return document.querySelectorAll("[data-result='passed'], [data-seal='pressed']");
}

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('sign-in', () => {
  it('refuses a key the API does not accept', async () => {
    openConsole({ apiKey: 'wax_wrong' });
    await screen.findByText(/That API key was not accepted/);
    expect(screen.queryByRole('heading', { name: 'Events' })).toBeNull();
  });

  it('sends its cookies to its own origin, so the staging gate sees the sign-in', async () => {
    const fetch = openConsole();
    await screen.findAllByRole('listitem');
    const modes = fetch.mock.calls.map(([input, init]) => new Request(input, init).credentials);
    expect(new Set(modes)).toEqual(new Set(['same-origin']));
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
    await checkNewest();
    await screen.findByText('Could not check');
    click('UTC');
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
    const reachEnd = watchListEnd();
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
    const zone = formatZone('2026-01-15T09:00', 'local');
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

  it('says so when a linked event does not exist', async () => {
    openConsole({ api: { total: 9 }, path: '/events?event=700' });
    await screen.findByText('Event 700 not found');
  });

  it.each(['abc', '0', '-3', '1.5', ''])('reads nothing for the event "%s"', async (seq) => {
    const fetch = openConsole({ api: { total: 9 }, path: `/events?event=${seq}` });
    await screen.findByText('Event not found');
    await screen.findAllByRole('listitem');
    const paths = fetch.mock.calls.map(([input, init]) => new URL(new Request(input, init).url));
    expect(paths.filter(({ pathname }) => pathname.startsWith('/v1/events/'))).toHaveLength(0);
  });

  it('opens a linked event that is older than the loaded page', async () => {
    openConsole({ path: '/events?event=3' });
    const panel = await screen.findByRole('complementary', { name: 'Open event' });
    await within(panel).findByText('Event 3');
    expect(document.querySelector("[data-seq='3']")).toBeNull();
    fireEvent.click(within(panel).getByRole('button', { name: 'Check this event' }));
    await within(panel).findByText('Hash check passed');
  });

  it('opens a linked event that the filters hide', async () => {
    openConsole({ api: { total: 9 }, path: '/events?action=no.such.action&event=4' });
    await screen.findByText('Event 4');
    await screen.findByText('No matching events');
  });

  it('explains a linked event that could not be read, and reads it on retry', async () => {
    let refuse = true;
    openConsole({
      path: '/events?event=3',
      wrap: (sample) => (input, init) =>
        refuse && new Request(input, init).url.includes('/v1/events/3')
          ? Promise.resolve(Response.json({ detail: 'This key cannot read.' }, { status: 403 }))
          : sample(input, init),
    });
    await screen.findByText('This key cannot read.');
    expect(screen.queryByText(/not found/)).toBeNull();
    refuse = false;
    fireEvent.click(screen.getByRole('button', { name: /retry|try again/i }));
    await screen.findByText('Event 3');
  });

  it('copies a link to the event without the filters or the key', async () => {
    const writeText = vi.fn(() => Promise.resolve());
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    openConsole({ api: { total: 9 }, path: '/events?action=no.such.action&event=4' });
    fireEvent.click(await screen.findByRole('button', { name: /Copy link/ }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/events?event=4`);
    });
  });
});

describe('reading the page', () => {
  it('switches every time to UTC and remembers only that', async () => {
    openConsole({ api: { total: 5 } });
    await openNewest();
    click('UTC');
    expect(screen.getAllByText(/^Times in UTC/).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'UTC' }).getAttribute('aria-pressed')).toBe('true');
    expect(localStorage.getItem('waxtrail.zone')).toBe('utc');
  });

  it('moves focus to the open event, and back to its row on Escape', async () => {
    openConsole({ api: { total: 5 } });
    const panel = await openNewest();
    await waitFor(() => {
      expect(document.activeElement).toBe(panel);
    });
    fireEvent.keyDown(panel, { key: 'Escape' });
    await waitFor(() => {
      expect(document.activeElement?.closest('[data-seq]')?.getAttribute('data-seq')).toBe('5');
    });
  });

  it('starts again from the newest event when the list has moved on', async () => {
    const reachEnd = watchListEnd();
    openConsole({
      wrap: onList((query) =>
        query.has('cursor') ? Response.json({ detail: 'Invalid cursor.' }, { status: 400 }) : null,
      ),
    });
    await screen.findAllByRole('listitem');
    await waitForListEndTrigger();
    act(reachEnd);
    await screen.findByText(/The list has moved on/);
    fireEvent.click(screen.getByRole('button', { name: /retry|try again/i }));
    await waitFor(() => {
      expect(screen.queryByText(/The list has moved on/)).toBeNull();
      expect(screen.getAllByRole('listitem')).toHaveLength(50);
    });
  });

  it('still opens when the newest page fails its integrity check', async () => {
    openConsole({
      wrap: onList(() => Response.json({ detail: 'Integrity.' }, { status: 409 })),
    });
    await screen.findByText(/failed its integrity check.*Verify the whole chain/);
    expect(await screen.findByRole('button', { name: 'Verify whole chain' })).toBeTruthy();
    expect(passedMarks()).toHaveLength(0);
  });

  it('offers a way back from an unknown address', async () => {
    openConsole({ path: '/nowhere' });
    expect((await screen.findByRole('link', { name: 'Go to events' })).getAttribute('href')).toBe(
      '/events',
    );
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
    expect(within(panel).getByText('Not checked yet.')).toBeTruthy();
    expect(panel.querySelector("[data-seal='sketched']")).toBeTruthy();
    fireEvent.click(within(panel).getByRole('button', { name: 'Check this event' }));
    await waitFor(() => {
      expect(panel.querySelector("[data-result='checking']")).toBeTruthy();
    });
    expect(passedMarks()).toHaveLength(0);
    act(() => {
      answer();
    });
    await within(panel).findByText('Hash check passed');
    expect(panel.querySelector("[data-seal='pressed']")).toBeTruthy();
    expect(
      within(panel).getByText(
        "Your browser recomputed this event's hash from the record shown here, and it matches. The Waxtrail server confirmed its link to event 8.",
      ),
    ).toBeTruthy();
  });

  it('reports a failed check', async () => {
    openConsole({ api: { total: 9, brokenAt: 9 } });
    const panel = await checkNewest();
    await within(panel).findByText('Hash check failed');
    expect(
      within(panel).getByText(/Your browser recomputed this event's hash.*does not match/),
    ).toBeTruthy();
    expect(within(panel).getByText(/compare it with your own logs/)).toBeTruthy();
    expect(panel.querySelector("[data-seal='cracked']")).toBeTruthy();
    expect(passedMarks()).toHaveLength(0);
  });

  it('fails when only the server finds the chain broken', async () => {
    openConsole({
      api: { total: 9 },
      wrap: onVerify((query) =>
        query.get('from_seq') === '1'
          ? null
          : Promise.resolve(
              Response.json({
                ok: false,
                organization_id: SAMPLE_ORGANIZATION,
                head: { seq: 9, hash: 'a' },
                from_seq: 9,
                to_seq: 9,
                checked: 0,
                broken_link: { seq: 9, reason: 'the previous hash does not match' },
              }),
            ),
      ),
    });
    const panel = await checkNewest();
    await within(panel).findByText('Hash check failed');
    expect(within(panel).getByText(/server found a problem at event 9/)).toBeTruthy();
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
    const panel = await checkNewest();
    await within(panel).findByText('Could not check');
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
    const panel = await checkNewest();
    await within(panel).findByText('Could not check');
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
      /^Hash check failed at event 700: the stored event does not match its hash\. Do not rely on/,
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
    await screen.findByText(
      'Partly checked: events 1 to 500 of 1,200. The rest could not be checked. Refused.',
    );
    expect(passedMarks()).toHaveLength(0);
  });
});
