import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { waitForListEndTrigger } from '@webbpulse/api-client/testing';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import {
  createSampleFetch,
  OTHER_SAMPLE_ORGANIZATION,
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

/** Opens the menu about the signed-in key and returns it. */
function openKeyMenu(): HTMLElement {
  fireEvent.keyDown(screen.getByRole('button', { name: /Console admin|Auditor/ }), {
    key: 'Enter',
  });
  return screen.getByRole('menu');
}

/** The organizations a key with two of them can read. */
const BOTH = [SAMPLE_ORGANIZATION, OTHER_SAMPLE_ORGANIZATION];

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
 * Reads what the event list route was asked for.
 *
 * @param fetch - The transport.
 * @param counting - Whether to read the requests for a total, or those for the list.
 * @returns Each such request's search parameters, oldest first.
 */
function eventQueries(
  fetch: ReturnType<typeof openConsole>,
  counting: boolean,
): Record<string, string>[] {
  return fetch.mock.calls
    .map(([input, init]) => new URL(new Request(input, init).url))
    .filter(({ pathname }) => pathname === '/v1/events')
    .filter(({ searchParams }) => searchParams.has('include_total') === counting)
    .map(({ searchParams }) => Object.fromEntries(searchParams));
}

/**
 * Reads what the event list was asked for.
 *
 * @param fetch - The transport.
 * @returns Each list request's search parameters, oldest first.
 */
function listQueries(fetch: ReturnType<typeof openConsole>): Record<string, string>[] {
  return eventQueries(fetch, false);
}

/**
 * Reads what the matching total was asked for.
 *
 * @param fetch - The transport.
 * @returns Each count request's search parameters, oldest first.
 */
function countQueries(fetch: ReturnType<typeof openConsole>): Record<string, string>[] {
  return eventQueries(fetch, true);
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
 * Builds a wrapper that answers the known filter values itself.
 *
 * @param answer - Returns the answer.
 * @returns The wrapper.
 */
function onFacets(answer: () => Response) {
  return (sample: Fetch): Fetch =>
    async (input, init) =>
      new URL(new Request(input, init).url).pathname === '/v1/facets'
        ? answer()
        : sample(input, init);
}

/**
 * Opens a filter's picker.
 *
 * @param label - The field's label.
 */
function openPicker(label: RegExp): void {
  fireEvent.click(screen.getByLabelText(label));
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
 * @returns A function that scrolls the end of the list into view, or out of it.
 */
function watchListEnd(): (inView?: boolean) => void {
  let reachEnd: (inView: boolean) => void = () => undefined;
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(callback: IntersectionObserverCallback) {
        reachEnd = (inView) => {
          callback(
            [{ isIntersecting: inView } as IntersectionObserverEntry],
            this as unknown as IntersectionObserver,
          );
        };
      }
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  );
  return (inView = true) => {
    reachEnd(inView);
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
    openKeyMenu();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    expect(screen.getByLabelText<HTMLInputElement>(/API key/).value).toBe('');
    expect(screen.queryByRole('heading', { name: 'Events' })).toBeNull();
  });

  it('sends only the new key after another one signs in, and outlives a late refusal of the old one', async () => {
    const nextKey = 'wax_next_test_key';
    let refuse = (_: Response): void => undefined;
    const late = new Promise<Response>((resolve) => {
      refuse = resolve;
    });
    let identityReads = 0;
    const fetch = openConsole({
      api: { total: 0 },
      wrap: (sample) => (input, init) => {
        const request = new Request(input, init);
        if (request.headers.get('authorization') === `Bearer ${nextKey}`) {
          return sample(request.url, { headers: { authorization: `Bearer ${API_KEY}` } });
        }
        identityReads += 1;
        return identityReads === 1 ? sample(input, init) : late;
      },
    });
    await screen.findByRole('heading', { name: 'No events yet' });
    await waitFor(() => {
      expect(identityReads).toBe(2);
    });
    openKeyMenu();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    const sentBefore = fetch.mock.calls.length;

    type(/API key/, nextKey);
    click('Open');
    await screen.findByRole('heading', { name: 'No events yet' });
    await act(async () => {
      refuse(Response.json({ detail: 'Refused.' }, { status: 401 }));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(screen.getByRole('heading', { name: 'No events yet' })).toBeTruthy();
    const keys = fetch.mock.calls
      .slice(sentBefore)
      .map(([input, init]) => new Request(input, init).headers.get('authorization'));
    expect(new Set(keys)).toEqual(new Set([`Bearer ${nextKey}`]));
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

describe('organizations', () => {
  it('needs only the key when it reads one organization', async () => {
    openConsole();
    await screen.findAllByRole('listitem');
    expect(screen.getByTitle('Organization').textContent).toBe(SAMPLE_ORGANIZATION);
    expect(screen.queryByRole('button', { name: /^Organization:/ })).toBeNull();
  });

  it('offers every organization, past the first page, and opens the one picked', async () => {
    const fetch = openConsole({
      api: { identity: { organizations: BOTH } },
      path: '/events?action=issue.created',
    });
    await screen.findByRole('heading', { name: 'Choose an organization' });
    expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual(BOTH);
    fireEvent.click(screen.getByRole('option', { name: OTHER_SAMPLE_ORGANIZATION }));
    await screen.findByRole('heading', { name: 'Events' });
    await waitFor(() => {
      expect(listQueries(fetch).at(-1)).toMatchObject({
        organization_id: OTHER_SAMPLE_ORGANIZATION,
        action: 'issue.created',
      });
    });
  });

  it('switches on the same screen and drops what belongs to the one left', async () => {
    const fetch = openConsole({
      api: { identity: { organizations: BOTH } },
      path: `/organizations/${SAMPLE_ORGANIZATION}/events?actor=a&action=issue.created&target_type=issue&target_id=t&event=3`,
    });
    fireEvent.click(await screen.findByRole('button', { name: /^Organization:/ }));
    fireEvent.click(await screen.findByRole('option', { name: OTHER_SAMPLE_ORGANIZATION }));
    await waitFor(() => {
      const { limit: _limit, ...query } = listQueries(fetch).at(-1) ?? {};
      expect(query).toEqual({
        organization_id: OTHER_SAMPLE_ORGANIZATION,
        action: 'issue.created',
        target_type: 'issue',
      });
    });
    expect(screen.getByRole('heading', { name: 'Events' })).toBeTruthy();
    expect(screen.queryByRole('complementary', { name: 'Open event' })).toBeNull();
  });

  it('refuses an organization the key cannot read, without asking for its events', async () => {
    const fetch = openConsole({ path: '/organizations/org_elsewhere/events' });
    await screen.findByRole('heading', { name: 'This key cannot open that organization' });
    expect(screen.queryByText('No events yet')).toBeNull();
    expect(listQueries(fetch)).toHaveLength(0);
    fireEvent.click(screen.getByRole('option', { name: SAMPLE_ORGANIZATION }));
    await screen.findAllByRole('listitem');
  });

  /**
   * Opens the console on an account whose organizations the test decides.
   *
   * @param identity - What `/v1/me` answers, read afresh on each request.
   * @returns The transport.
   */
  function openAccount(identity: { scopes: string[]; organizations: string[] }) {
    return openConsole({
      wrap: (sample) => (input, init) =>
        new URL(new Request(input, init).url).pathname === '/v1/me'
          ? Promise.resolve(Response.json({ key_id: 'k', name: '', ...identity }))
          : sample(input, init),
    });
  }

  it('shows how to send the first event, and opens its organization when it arrives', async () => {
    const identity = { scopes: ['events:read'], organizations: [] as string[] };
    openAccount(identity);
    const request = await screen.findByLabelText('Request that sends an event, in curl');
    expect(request.textContent).toContain('/v1/events');
    expect(request.textContent).toContain('$WAXTRAIL_API_KEY');
    expect(screen.queryByRole('button', { name: 'Create an ingest key' })).toBeNull();
    const reference = screen.getByRole('link', { name: 'API reference (opens a new tab)' });
    expect(reference.getAttribute('href')).toBe('/reference');
    expect(reference.getAttribute('target')).toBe('_blank');
    identity.organizations = [SAMPLE_ORGANIZATION];
    fireEvent.focus(window);
    await screen.findAllByRole('listitem');
    await screen.findAllByText('Your first event arrived');
  });

  it('writes the request in Python and TypeScript too', async () => {
    openAccount({ scopes: ['events:read'], organizations: [] });
    for (const language of ['Python', 'TypeScript']) {
      const tab = await screen.findByRole('tab', { name: language });
      fireEvent.mouseDown(tab);
      const request = screen.getByLabelText(`Request that sends an event, in ${language}`);
      expect(request.textContent).toContain('WAXTRAIL_API_KEY');
      expect(request.textContent).toContain('/v1/events');
    }
  });

  it('copies a key created in the guide on its own, never in a command', async () => {
    const writeText = vi.fn((_text: string) => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    const identity = {
      scopes: ['events:read', 'events:write', 'org:manage'],
      organizations: [] as string[],
    };
    const fetch = openAccount(identity);
    fireEvent.click(await screen.findByRole('button', { name: 'Create an ingest key' }));
    type(/Name/, 'First ingest');
    click('Create key');
    await screen.findByText('Copy your new key');
    identity.organizations = ['waxtrail'];
    const secret = screen.getByText(/_made_up_secret$/).textContent;
    click('I have stored it');

    expect(document.documentElement.outerHTML).not.toContain(secret);
    for (const name of ['Copy key command', 'Copy new key', 'Copy request']) {
      click(name);
    }
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(3);
    });
    const [command, key, request] = writeText.mock.calls.map(([text]) => text);
    expect(key).toBe(secret);
    expect(command).toContain('WAXTRAIL_API_KEY');
    expect(`${command} ${request}`).not.toContain(secret);
    const created = fetch.mock.calls
      .map(([input, init]) => new Request(input, init))
      .find(({ method }) => method === 'POST');
    expect(await created?.json()).toMatchObject({ scopes: ['events:write'] });
    fireEvent.focus(window);
    await screen.findByRole('link', { name: 'See them' });
    expect(screen.queryByText('Your first event arrived')).toBeNull();
    Reflect.deleteProperty(navigator, 'clipboard');
  });

  it('says so when it cannot look for the first event', async () => {
    let reads = 0;
    openConsole({
      api: { identity: { organizations: [] } },
      wrap: (sample) => (input, init) => {
        if (new URL(new Request(input, init).url).pathname !== '/v1/me') {
          return sample(input, init);
        }
        reads += 1;
        return reads === 1
          ? sample(input, init)
          : Promise.resolve(Response.json({ detail: 'Down.' }, { status: 500 }));
      },
    });
    await screen.findByText('Could not look for the event. Trying again.');
  });

  it('leads back to the organization that was open before the keys page', async () => {
    openConsole({
      api: { identity: { organizations: BOTH } },
      path: `/organizations/${OTHER_SAMPLE_ORGANIZATION}/events`,
    });
    fireEvent.click(await screen.findByRole('link', { name: 'Keys' }));
    fireEvent.click(await screen.findByRole('link', { name: 'Events' }));
    expect(
      await screen.findByRole('button', { name: `Organization: ${OTHER_SAMPLE_ORGANIZATION}` }),
    ).toBeTruthy();
  });

  it('says when the key cannot read events, and opens the keys page if it can', async () => {
    openConsole({ api: { identity: { scopes: ['org:manage'], organizations: [] } } });
    await screen.findByRole('heading', { name: 'API keys' });
    fireEvent.click(screen.getByRole('link', { name: 'Events' }));
    await screen.findByText('This key cannot read events');
  });
});

describe('the key menu', () => {
  it('flags a key that can change data and suggests a read-only one', async () => {
    openConsole();
    await screen.findAllByRole('listitem');
    expect(screen.getByRole('button', { name: /Console admin/ }).textContent).toContain(
      'Can write',
    );
    const menu = openKeyMenu();
    expect(menu.textContent).toContain('events:read, events:write, org:manage');
    expect(menu.textContent).toContain(SAMPLE_ORGANIZATION);
    expect(menu.textContent).toContain('use a read-only key');
    expect(document.documentElement.outerHTML).not.toContain(API_KEY.slice(0, 12));
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Create a read-only key' }));
    await screen.findByRole('heading', { name: 'API keys' });
  });

  it('does not flag a read-only key', async () => {
    openConsole({ api: { identity: { name: 'Auditor', scopes: ['events:read'] } } });
    await screen.findAllByRole('listitem');
    const menu = openKeyMenu();
    expect(document.body.textContent).not.toContain('Can write');
    expect(menu.textContent).not.toContain('can change data');
    expect(within(menu).queryByRole('menuitem', { name: 'Create a read-only key' })).toBeNull();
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

  it('tells screen readers where each row is in its day, across blocks of rows', async () => {
    const reachEnd = watchListEnd();
    openConsole({ api: { total: 120 } });
    await screen.findAllByRole('listitem');
    for (const loaded of [100, 120]) {
      await waitForListEndTrigger();
      act(() => {
        reachEnd();
      });
      act(() => {
        reachEnd(false);
      });
      await waitFor(() => {
        expect(screen.getAllByRole('listitem')).toHaveLength(loaded);
      });
      const days = screen
        .getAllByRole('list')
        .filter((list) => list.querySelector('[data-seq]') !== null);
      days.forEach((day, index) => {
        const rows = within(day).getAllByRole('listitem');
        const open = loaded < 120 && index === days.length - 1;
        expect(rows.map((row) => row.getAttribute('aria-posinset'))).toEqual(
          rows.map((_, at) => String(at + 1)),
        );
        expect(new Set(rows.map((row) => row.getAttribute('aria-setsize')))).toEqual(
          new Set([open ? '-1' : String(rows.length)]),
        );
      });
    }
  });

  it('joins the chain across blocks of rows', async () => {
    const reachEnd = watchListEnd();
    openConsole({ api: { total: 120 } });
    await screen.findAllByRole('listitem');
    await waitForListEndTrigger();
    act(() => {
      reachEnd();
    });
    await waitFor(() => {
      expect(screen.getAllByRole('listitem')).toHaveLength(100);
    });
    const links = screen.getAllByRole('listitem').map((row) => row.dataset['link']);
    expect(new Set(links.slice(0, -1))).toEqual(new Set(['joined']));
    expect(links.at(-1)).toBe('end');
  });

  it('filters by action and marks the gaps in the chain', async () => {
    const fetch = openConsole({ api: { total: 20 } });
    fireEvent.click(await screen.findByText('Filters'));
    openPicker(/^Action/);
    fireEvent.click(await screen.findByRole('option', { name: 'issue.created' }));
    click('Apply filters');
    await screen.findByText('That is the oldest matching event.');
    expect(screen.getByText('Filters (1)')).toBeTruthy();
    const urls = fetch.mock.calls.map(([input, init]) => new Request(input, init).url);
    expect(urls.some((url) => url.includes('action=issue.created'))).toBe(true);
    expect(screen.getAllByRole('listitem')[0]?.dataset['link']).toBe('gap');
  });

  it("shows the API's total for the filters, not the rows loaded", async () => {
    const fetch = openConsole({
      path: '/events?action=issue.created',
      wrap: onList((query) =>
        query.get('include_total') === 'true'
          ? Response.json({ events: [], total: 1234, total_is_lower_bound: false })
          : null,
      ),
    });
    await screen.findByText('1,234 matching events');
    expect(countQueries(fetch)[0]).toMatchObject({
      action: 'issue.created',
      limit: '1',
    });
  });

  it('drops the old total as soon as the filters change', async () => {
    openConsole({
      path: '/events?action=issue.created',
      wrap: (sample) => (input, init) => {
        const query = new URL(new Request(input, init).url).searchParams;
        return query.has('include_total') && query.has('target_type')
          ? new Promise<Response>(() => undefined)
          : sample(input, init);
      },
    });
    await screen.findByText(/^\d+ matching events$/);
    openPicker(/^Target type/);
    fireEvent.click(await screen.findByRole('option', { name: 'issue' }));
    click('Apply filters');
    await screen.findByText('Filters (2)');
    expect(screen.queryByText(/matching events$/)).toBeNull();
  });

  it('counts again when the reader returns to filters counted before', async () => {
    let total = 3;
    openConsole({
      path: '/events?action=issue.created',
      wrap: onList((query) =>
        query.get('include_total') === 'true'
          ? Response.json({
              events: [],
              total: query.get('action') === 'issue.created' ? total : 2,
              total_is_lower_bound: false,
            })
          : null,
      ),
    });
    await screen.findByText('3 matching events');
    openPicker(/^Action/);
    fireEvent.click(await screen.findByRole('option', { name: 'issue.updated' }));
    click('Apply filters');
    await screen.findByText('2 matching events');
    total = 4;
    openPicker(/^Action/);
    fireEvent.click(await screen.findByRole('option', { name: 'issue.created' }));
    click('Apply filters');
    await screen.findByText('4 matching events');
  });

  it('calls a capped total a lower bound', async () => {
    openConsole({
      path: '/events?action=issue.created',
      wrap: onList((query) =>
        query.get('include_total') === 'true'
          ? Response.json({ events: [], total: 10_000, total_is_lower_bound: true })
          : null,
      ),
    });
    await screen.findByText('At least 10,000 matching events');
  });

  it('shows no number while the count is not known, and counts nothing without filters', async () => {
    const wrap = onList((query) =>
      query.get('include_total') === 'true'
        ? Response.json({ detail: 'Try later.' }, { status: 503 })
        : null,
    );
    const filtered = openConsole({
      api: { total: 20 },
      path: '/events?action=issue.created',
      wrap,
    });
    await screen.findByText('That is the oldest matching event.');
    await waitFor(() => {
      expect(countQueries(filtered).length).toBeGreaterThan(0);
    });
    expect(screen.queryByText(/matching events?$/)).toBeNull();
    cleanup();
    const unfiltered = openConsole({ api: { total: 20 } });
    await screen.findByText('That is the start of the chain.');
    expect(countQueries(unfiltered)).toHaveLength(0);
  });

  it('says when known values are left out, and still takes one typed exactly', async () => {
    const fetch = openConsole({
      api: { total: 20 },
      wrap: onFacets(() =>
        Response.json({ actions: ['issue.created'], target_types: [], truncated: true }),
      ),
    });
    fireEvent.click(await screen.findByText('Filters'));
    openPicker(/^Action/);
    expect(
      await screen.findByText('Some values are not listed. Type an exact value to use it.'),
    ).toBeTruthy();
    fireEvent.change(screen.getByRole('combobox', { name: 'Action' }), {
      target: { value: ' release.deployed ' },
    });
    fireEvent.click(screen.getByRole('option', { name: 'Use “release.deployed”' }));
    click('Apply filters');
    await screen.findByText('That is the oldest matching event.');
    expect(listQueries(fetch).at(-1)?.['action']).toBe('release.deployed');
  });

  it('still filters when the known values cannot be read', async () => {
    const fetch = openConsole({
      api: { total: 20 },
      wrap: onFacets(() => Response.json({ detail: 'Not found.' }, { status: 404 })),
    });
    fireEvent.click(await screen.findByText('Filters'));
    openPicker(/^Target type/);
    expect(
      await screen.findByText('The known values could not be loaded. Type an exact value.'),
    ).toBeTruthy();
    fireEvent.change(screen.getByRole('combobox', { name: 'Target type' }), {
      target: { value: 'issue' },
    });
    fireEvent.click(screen.getByRole('option', { name: 'Use “issue”' }));
    click('Apply filters');
    await screen.findByText('That is the oldest matching event.');
    expect(listQueries(fetch).at(-1)?.['target_type']).toBe('issue');
  });

  it('clears a filter when its value is picked again', async () => {
    const fetch = openConsole({
      api: { total: 20 },
      path: `/organizations/${SAMPLE_ORGANIZATION}/events?action=issue.created`,
    });
    await screen.findByText('Filters (1)');
    openPicker(/^Action/);
    fireEvent.click(await screen.findByRole('option', { name: 'issue.created' }));
    click('Apply filters');
    await screen.findByText('Filters');
    expect(listQueries(fetch).at(-1)).not.toHaveProperty('action');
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

  it('shows every event as unfiltered, and says why, when a link has a target ID alone', async () => {
    const fetch = openConsole({
      path: `/organizations/${SAMPLE_ORGANIZATION}/events?target_id=iss_1`,
    });
    await screen.findAllByRole('listitem');
    screen.getByText(/has a target ID but no target type/);
    expect(screen.queryByText(/^Filters \(/)).toBeNull();
    expect(screen.queryByText(/matching events?$/)).toBeNull();
    expect(listQueries(fetch).at(-1)).not.toHaveProperty('target_id');
    expect(countQueries(fetch)).toHaveLength(0);
  });

  it('treats a filter of only spaces in a link as unset', async () => {
    const fetch = openConsole({
      path: `/organizations/${SAMPLE_ORGANIZATION}/events?actor=%20&action=%20issue.created%20`,
    });
    await screen.findByText('Filters (1)');
    await screen.findAllByRole('listitem');
    expect(listQueries(fetch).at(-1)).not.toHaveProperty('actor');
    expect(listQueries(fetch).at(-1)).toHaveProperty('action', 'issue.created');
  });

  it('asks for a target type before filtering by target ID', async () => {
    openConsole({ api: { total: 5 } });
    fireEvent.click(await screen.findByText('Filters'));
    type(/^Target ID/, 'iss_1');
    click('Apply filters');
    expect(screen.getByText('Add the target type to filter by target ID.')).toBeTruthy();
  });

  it('says so when the organization has no events', async () => {
    openConsole({
      api: { total: 0, identity: { organizations: [SAMPLE_ORGANIZATION] } },
    });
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
      expect(writeText).toHaveBeenCalledWith(
        `${window.location.origin}/organizations/${SAMPLE_ORGANIZATION}/events?event=4`,
      );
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
