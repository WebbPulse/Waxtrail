import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import type { DayProof } from './api/schemas';
import { eventsPath } from './components/organizations';
import { createSampleFetch, SAMPLE_ORGANIZATION } from './fixtures/sample-api';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/** Changes the sample API's answer to a request, or returns null to keep it. */
type Change = (request: Request, askSample: () => Promise<Response>) => Promise<Response> | null;

/**
 * Tells whether a request asks for a day's proof.
 *
 * @param request - The request.
 * @returns True when it does.
 */
function asksForProof(request: Request): boolean {
  return new URL(request.url).pathname.endsWith('/proof');
}

/**
 * Tells whether a request reads one event.
 *
 * @param request - The request.
 * @returns True when it does.
 */
function asksForEvent(request: Request): boolean {
  return /^\/v1\/events\/\d+$/.test(new URL(request.url).pathname);
}

/**
 * Alters a day's proof on its way to the console.
 *
 * @param alter - Makes the altered answer.
 * @returns The change.
 */
function alterProof(alter: (answer: DayProof) => unknown): Change {
  return (request, askSample) =>
    asksForProof(request)
      ? askSample().then(async (response) =>
          Response.json(alter((await response.json()) as DayProof)),
        )
      : null;
}

/**
 * Signs in on the events page and opens the daily proof.
 *
 * @param change - Changes some answers.
 * @returns The dialog.
 */
async function openProof(change: Change = () => null): Promise<HTMLElement> {
  const sample = createSampleFetch({ total: 300, apiKey: API_KEY });
  const fetch: typeof globalThis.fetch = (input, init) => {
    const request = new Request(input, init);
    return change(request, () => sample(request)) ?? sample(request);
  };
  render(
    <MemoryRouter initialEntries={[eventsPath(SAMPLE_ORGANIZATION)]}>
      <App apiBaseUrl="http://api.test" fetch={fetch} />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
  fireEvent.click(screen.getByRole('button', { name: 'Open' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Daily proof' }));
  return screen.getByRole('dialog', { name: 'Daily proof' });
}

/**
 * Checks the chosen day and waits for the result.
 *
 * @param dialog - The dialog.
 * @returns What the result area says.
 */
async function checkDay(dialog: HTMLElement): Promise<string> {
  fireEvent.click(within(dialog).getByRole('button', { name: 'Check this day' }));
  const status = within(dialog).getByRole('status');
  await waitFor(() => {
    expect(status.textContent).not.toMatch(/^(Not checked yet|Checking this day)\.$/);
  });
  return status.textContent;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'], now: Date.parse('2026-12-27T18:00:00Z') });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('the daily proof', () => {
  it('starts on the last ended UTC day and claims nothing before a check', async () => {
    const dialog = await openProof();
    expect(within(dialog).getByLabelText<HTMLInputElement>(/Day/).value).toBe('2026-12-26');
    expect(within(dialog).getByRole('status').textContent).toBe('Not checked yet.');
  });

  it('says what the browser recomputed, where the root is and what was not checked', async () => {
    const dialog = await openProof();
    expect(await checkDay(dialog)).toMatch(
      /^Daily proof passed.*Recomputed in your browser: event \d+ still has the hash anchored on December 26, 2026/,
    );
    expect(dialog.textContent).toContain('roots/2026-12-26/root.json');
    expect(dialog.textContent).toContain("does not check the root's signature");
  });

  it('fails a proof that does not lead to the root', async () => {
    const dialog = await openProof(
      alterProof((answer) => ({ ...answer, proof: { ...answer.proof, path: ['f'.repeat(64)] } })),
    );
    expect(await checkDay(dialog)).toMatch(/^Daily proof failed.*does not lead to the root/);
  });

  it('fails a proof made for another organization or day', async () => {
    const dialog = await openProof(
      alterProof((answer) => ({ ...answer, proof: { ...answer.proof, date: '2026-12-25' } })),
    );
    expect(await checkDay(dialog)).toMatch(/^Daily proof failed.*another organization or day/);
  });

  it('fails when the anchored event has changed since', async () => {
    const dialog = await openProof((request, askSample) =>
      asksForEvent(request)
        ? askSample().then(async (response) =>
            Response.json({ ...((await response.json()) as object), action: 'issue.tampered' }),
          )
        : null,
    );
    expect(await checkDay(dialog)).toMatch(/^Daily proof failed.*does not match the hash anchored/);
  });

  it.each([
    [404, /no longer has that event/],
    [409, /no longer matches its own hash/],
  ])('fails when the API answers %i for the anchored event', async (status, reason) => {
    const dialog = await openProof((request) =>
      asksForEvent(request) ? Promise.resolve(Response.json({}, { status })) : null,
    );
    const said = await checkDay(dialog);
    expect(said).toMatch(/^Daily proof failed/);
    expect(said).toMatch(reason);
  });

  it('says a day has no root yet, and drops the last result when the day changes', async () => {
    const dialog = await openProof();
    await checkDay(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Day/), { target: { value: '2020-01-01' } });
    expect(within(dialog).getByRole('status').textContent).toBe('Not checked yet.');
    expect(await checkDay(dialog)).toMatch(
      /^No root to check.*January 1, 2020 covers this organization/,
    );
  });

  it('never calls a check that could not run a pass or a failure', async () => {
    const dialog = await openProof((request) =>
      asksForProof(request) ? Promise.resolve(Response.json({}, { status: 503 })) : null,
    );
    expect(await checkDay(dialog)).toBe('Could not check');
    expect(within(dialog).getByRole('button', { name: /again|retry/i })).toBeTruthy();
  });
});
