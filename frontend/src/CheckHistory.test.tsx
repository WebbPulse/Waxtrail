import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { waitForListEndTrigger } from '@webbpulse/api-client/testing';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import type { CheckRun } from './api/schemas';
import { eventsPath } from './components/organizations';
import {
  createSampleFetch,
  sampleChecks,
  SAMPLE_ORGANIZATION,
  type SampleApiOptions,
} from './fixtures/sample-api';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/** Answers a request itself, or returns null for the sample API, which it may also ask first. */
type Answer = (
  request: Request,
  askSample: () => Promise<Response>,
) => Response | Promise<Response> | null;

/**
 * Signs in on the events page.
 *
 * @param api - What the sample API holds.
 * @param answer - Answers some requests itself.
 * @returns Every request made so far.
 */
function openEvents(api: SampleApiOptions = {}, answer: Answer = () => null): Request[] {
  const sample = createSampleFetch({ total: 1200, apiKey: API_KEY, ...api });
  const requests: Request[] = [];
  const fetch: typeof globalThis.fetch = async (input, init) => {
    const request = new Request(input, init);
    requests.push(request.clone());
    return answer(request, () => sample(request)) ?? sample(request);
  };
  render(
    <MemoryRouter initialEntries={[eventsPath(SAMPLE_ORGANIZATION)]}>
      <App apiBaseUrl="http://api.test" fetch={fetch} />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
  fireEvent.click(screen.getByRole('button', { name: 'Open' }));
  return requests;
}

/**
 * Tells whether a request is about recorded checks.
 *
 * @param request - The request.
 * @param method - Its method.
 * @returns True when it is.
 */
function isCheckRequest(request: Request, method: 'GET' | 'POST'): boolean {
  return request.method === method && new URL(request.url).pathname === '/v1/verify-runs';
}

/** Stands in for the browser's scroll observer, and returns what scrolls to the end of the newest list. */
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

/** Opens the check history and returns its dialog. */
async function openHistory(): Promise<HTMLElement> {
  fireEvent.click(await screen.findByRole('button', { name: 'Check history' }));
  return screen.getByRole('dialog', { name: 'Check history' });
}

/**
 * Builds the newest check as one that ended or stopped another way.
 *
 * @param newest - What sets it apart.
 * @returns What the sample API holds.
 */
function lastCheck(newest: Partial<CheckRun>): SampleApiOptions {
  return { checks: sampleChecks(1, newest) };
}

/**
 * Finds the strip that says what the last check found.
 *
 * @param text - Part of what it says.
 * @returns The strip's result, such as `passed`.
 */
async function stripResult(text: RegExp): Promise<string | undefined> {
  const said = await screen.findByText(text);
  return said.closest<HTMLElement>('.wt-status')?.dataset['result'];
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('the last recorded check', () => {
  it('says never checked when there is none, and shows no pass', async () => {
    openEvents();
    expect(await stripResult(/^Never checked on the record$/)).toBe('idle');
  });

  it('states when it ran, its range and what is not covered', async () => {
    openEvents({ total: 1284, checks: sampleChecks(3) });
    expect(
      await stripResult(
        /^Last checked .*2026.*It passed for events 1 to 1,200.* 84 newer events are not covered\.$/,
      ),
    ).toBe('passed');
  });

  it('names the event a failed check broke at', async () => {
    openEvents(
      lastCheck({
        status: 'failed',
        to_seq: 699,
        broken_link: { seq: 700, reason: 'the stored event does not match its hash' },
      }),
    );
    expect(await stripResult(/It failed at event 700: .* Do not rely on/)).toBe('failed');
  });

  it('never calls an unfinished check a pass', async () => {
    openEvents(lastCheck({ status: 'unfinished', to_seq: 500, checked: 500 }));
    expect(
      await stripResult(
        /^Last check started .*did not finish\. It covered events 1 to 500 of 1,200/,
      ),
    ).toBe('unchecked');
  });

  it('does not take a pass that skipped events, or missed its checkpoint, at its word', async () => {
    openEvents(lastCheck({ checked: 900 }));
    expect(await stripResult(/It did not finish/)).toBe('unchecked');
    cleanup();
    openEvents(
      lastCheck({
        checkpoint: { seq: 1200, hash: 'ab', anchored_at: '2026-12-27T00:00:00Z', matches: false },
      }),
    );
    expect(
      await stripResult(
        /It failed: the events do not match the checkpoint anchored at event 1,200/,
      ),
    ).toBe('failed');
  });

  it('does not say never checked when the answer could not be read', async () => {
    openEvents({}, (request) =>
      isCheckRequest(request, 'GET')
        ? Response.json({ detail: 'This key cannot verify.' }, { status: 403 })
        : null,
    );
    expect(await stripResult(/^The last recorded check could not be loaded\.$/)).toBe('idle');
    expect(screen.queryByText(/Never checked/)).toBeNull();
  });
});

describe('the check history', () => {
  it('lists checks newest first and reads older ones at the end of the list', async () => {
    const reachEnd = watchListEnd();
    const requests = openEvents({ checks: sampleChecks(45) });
    await waitForListEndTrigger();
    const dialog = await openHistory();
    expect(await within(dialog).findAllByRole('listitem')).toHaveLength(20);
    await waitForListEndTrigger({ count: 2 });
    act(reachEnd);
    await vi.waitFor(() => {
      expect(within(dialog).getAllByRole('listitem')).toHaveLength(45);
    });
    const cursors = requests
      .filter((request) => isCheckRequest(request, 'GET'))
      .map(({ url }) => new URL(url).searchParams.get('cursor'));
    expect(cursors.slice(-2)).toEqual([19, 39].map((at) => sampleChecks(45)[at]?.run_id));
  });

  it('says so when there are none, and records nothing by being opened', async () => {
    const requests = openEvents();
    const dialog = await openHistory();
    await within(dialog).findByText('Never checked on the record.');
    expect(requests.some((request) => isCheckRequest(request, 'POST'))).toBe(false);
  });

  it('records a check to its end and then shows it as the last one', async () => {
    const requests = openEvents();
    const dialog = await openHistory();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Record a check' }));
    await within(dialog).findByText(/It passed for events 1 to 1,200/);
    const bodies = await Promise.all(
      requests
        .filter((request) => isCheckRequest(request, 'POST'))
        .map((request) => request.json() as Promise<unknown>),
    );
    const run = { organization_id: SAMPLE_ORGANIZATION, run_id: expect.any(String) as string };
    expect(bodies).toEqual([{ organization_id: SAMPLE_ORGANIZATION }, run, run]);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
    await screen.findByText(/^Last checked .*It passed for events 1 to 1,200/);
  });

  it('shows the check just recorded when closed and opened again', async () => {
    openEvents();
    const first = await openHistory();
    await within(first).findByText('Never checked on the record.');
    fireEvent.click(within(first).getByRole('button', { name: 'Record a check' }));
    await within(first).findByText(/It passed for events 1 to 1,200/);
    fireEvent.click(within(first).getByRole('button', { name: 'Close' }));
    const second = await openHistory();
    expect(within(second).queryByText('Never checked on the record.')).toBeNull();
    await within(second).findByText(/It passed for events 1 to 1,200/);
  });

  it('continues the same check after it stopped', async () => {
    let posts = 0;
    const requests = openEvents({}, (request) => {
      posts += isCheckRequest(request, 'POST') ? 1 : 0;
      return isCheckRequest(request, 'POST') && posts === 2
        ? Response.json({ detail: 'Busy.' }, { status: 503 })
        : null;
    });
    const dialog = await openHistory();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Record a check' }));
    await within(dialog).findByText(/^The result could not be recorded yet/);
    fireEvent.click(
      await within(dialog).findByRole('button', { name: /^Continue the check started/ }),
    );
    await within(dialog).findByText(/It passed for events 1 to 1,200/);
    expect(within(dialog).getAllByRole('listitem')).toHaveLength(1);
    expect(requests.filter((request) => isCheckRequest(request, 'POST'))).toHaveLength(4);
  });

  it('continues a check whose first request started it but got no result', async () => {
    let posts = 0;
    const requests = openEvents({}, (request, askSample) => {
      posts += isCheckRequest(request, 'POST') ? 1 : 0;
      return isCheckRequest(request, 'POST') && posts === 1
        ? askSample().then(() => Response.json({ detail: 'Busy.' }, { status: 503 }))
        : null;
    });
    const dialog = await openHistory();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Record a check' }));
    const again = await within(dialog).findByRole('button', { name: /^Continue the check/ });
    fireEvent.click(again);
    expect(document.activeElement).toBe(within(dialog).getByRole('status'));
    await within(dialog).findByText(/It passed for events 1 to 1,200/);
    expect(within(dialog).getAllByRole('listitem')).toHaveLength(1);
    const [first, second] = requests.filter((request) => isCheckRequest(request, 'POST'));
    expect(await first?.json()).not.toHaveProperty('run_id');
    expect(await second?.json()).toHaveProperty('run_id');
  });

  it('continues a check left unfinished in an earlier visit, with the key that started it', async () => {
    const left = {
      status: 'unfinished',
      to_seq: 500,
      checked: 500,
      key_id: 'key_console',
    } as const;
    const requests = openEvents(lastCheck({ ...left, head_seq: 1200 }));
    const dialog = await openHistory();
    fireEvent.click(await within(dialog).findByRole('button', { name: /^Continue the check/ }));
    await within(dialog).findByText(/It passed for events 1 to 1,200/);
    const [first] = requests.filter((request) => isCheckRequest(request, 'POST'));
    expect(await first?.json()).toEqual({
      organization_id: SAMPLE_ORGANIZATION,
      run_id: sampleChecks(1)[0]?.run_id,
    });
    expect(within(dialog).queryByRole('button', { name: /^Continue the check/ })).toBeNull();
  });

  it('offers no way to continue a check another key started', async () => {
    openEvents(lastCheck({ status: 'unfinished', to_seq: 500, checked: 500 }));
    const dialog = await openHistory();
    await within(dialog).findByText(/It did not finish/);
    expect(within(dialog).queryByRole('button', { name: /^Continue the check/ })).toBeNull();
  });

  it('does not blame an event when the check moved on elsewhere', async () => {
    openEvents({}, (request) =>
      isCheckRequest(request, 'POST') ? Response.json({ detail: 'Moved.' }, { status: 409 }) : null,
    );
    const dialog = await openHistory();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Record a check' }));
    await within(dialog).findByText(/already being continued somewhere else/);
    expect(within(dialog).queryByText(/integrity check/)).toBeNull();
  });
});
