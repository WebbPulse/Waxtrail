import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import { eventsPath } from './components/organizations';
import {
  createSampleFetch,
  SAMPLE_ORGANIZATION,
  type SampleApiOptions,
} from './fixtures/sample-api';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/** What to open the events page with. */
interface Opening {
  /** What the sample API holds. */
  api?: SampleApiOptions;
  /** The filters in the address. */
  search?: string;
  /** Answers some requests itself, or returns null for the sample API. */
  answer?: (request: Request) => Response | null;
}

/**
 * Signs in on the events page.
 *
 * @param opening - What to open it with.
 * @returns Every request made so far.
 */
function openEvents({ api, search = '', answer = () => null }: Opening = {}): Request[] {
  const sample = createSampleFetch({ total: 120, apiKey: API_KEY, ...api });
  const requests: Request[] = [];
  const fetch: typeof globalThis.fetch = async (input, init) => {
    const request = new Request(input, init);
    requests.push(request.clone());
    return answer(request) ?? sample(request);
  };
  render(
    <MemoryRouter initialEntries={[`${eventsPath(SAMPLE_ORGANIZATION)}${search}`]}>
      <App apiBaseUrl="http://api.test" fetch={fetch} />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
  click('Open');
  return requests;
}

/**
 * Clicks a button.
 *
 * @param name - The button's name.
 */
function click(name: string): void {
  fireEvent.click(screen.getByRole('button', { name }));
}

/** Opens the export dialog and returns it. */
async function openDialog(): Promise<HTMLElement> {
  fireEvent.click(await screen.findByRole('button', { name: 'Export events' }));
  return screen.getByRole('dialog', { name: 'Export events' });
}

/**
 * Reads what the exports were started with.
 *
 * @param requests - The requests made.
 * @returns Each start request's body.
 */
function startBodies(requests: readonly Request[]): Promise<unknown[]> {
  return Promise.all(
    requests
      .filter(({ method, url }) => method === 'POST' && url.endsWith('/v1/exports'))
      .map((request) => request.clone().json() as Promise<unknown>),
  );
}

/** Matches the API's answer about one export. */
const EXPORT_PATH = /\/v1\/exports\/[^/]+$/;

/** The addresses the console handed to the browser to download. */
let downloads: string[];

beforeEach(() => {
  downloads = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    downloads.push(this.href);
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Exporting events', () => {
  it('says it holds every event when nothing is filtered', async () => {
    const requests = openEvents();
    const dialog = await openDialog();

    expect(dialog.textContent).toContain(`Every event recorded for ${SAMPLE_ORGANIZATION}`);
    expect(dialog.textContent).toContain('seq, prev_hash and hash');
    expect(await startBodies(requests)).toEqual([]);
  });

  it('exports with the filters of the list, then downloads through a fresh link', async () => {
    const requests = openEvents({
      search: '?action=issue.created&from=2026-12-01T00:00:00.000Z',
    });
    const dialog = await openDialog();
    within(dialog).getByText('issue.created');
    within(dialog).getByText('From');

    click('Start export');
    await screen.findByText(/Preparing the CSV export/);
    expect(await startBodies(requests)).toEqual([
      {
        organization_id: SAMPLE_ORGANIZATION,
        action: 'issue.created',
        from: '2026-12-01T00:00:00.000Z',
        format: 'csv',
      },
    ]);

    const button = await screen.findByRole('button', { name: 'Download CSV' }, { timeout: 5_000 });
    screen.getByText(/CSV export ready: \d+ events\./);
    const reads = requests.filter(({ url }) => EXPORT_PATH.test(url)).length;
    fireEvent.click(button);
    await waitFor(() => {
      expect(downloads).toEqual([expect.stringMatching(/^https:\/\/exports\.invalid\/.+\.csv$/)]);
    });
    expect(requests.filter(({ url }) => EXPORT_PATH.test(url))).toHaveLength(reads + 1);
  }, 10_000);

  it('says why an export failed and lets the reader start another', async () => {
    openEvents({ api: { exportError: 'too_large' } });
    await openDialog();
    click('Start export');

    await screen.findByText(/file would be too large\. Choose a shorter/, {}, { timeout: 5_000 });
    expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
    click('Dismiss');
    screen.getByRole('button', { name: 'Export events' });
  }, 10_000);

  it.each([
    [
      Response.json({ detail: 'Slow down.' }, { status: 429, headers: { 'Retry-After': '1200' } }),
      'Try again in 20 minutes.',
    ],
    [
      Response.json({ detail: 'Exports are not configured in this environment.' }, { status: 503 }),
      'Exports are not configured in this environment.',
    ],
  ])('keeps the dialog open when an export cannot start', async (refusal, message) => {
    openEvents({ answer: ({ method }) => (method === 'POST' ? refusal.clone() : null) });
    const dialog = await openDialog();
    click('Start export');

    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toContain(message);
  });

  it('never follows a download link that is not HTTPS', async () => {
    openEvents({
      answer: ({ url }) =>
        EXPORT_PATH.test(url)
          ? Response.json({
              export_id: 'x',
              status: 'complete',
              events: 1,
              download_url: 'javascript:alert(1)',
            })
          : null,
    });
    await openDialog();
    click('Start export');

    await screen.findByText(/Still trying/);
    expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
    expect(downloads).toEqual([]);
  });
});
