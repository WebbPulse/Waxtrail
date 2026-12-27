import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import { createSampleFetch, SAMPLE_ORGANIZATION } from './fixtures/sample-api';
import { PHONE_QUERY } from './phone';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/**
 * Answers media queries as a phone does.
 *
 * @param media - The query.
 * @returns The answer.
 */
function matchPhone(media: string): MediaQueryList {
  return Object.assign(new EventTarget(), {
    matches: media === PHONE_QUERY,
    media,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
  });
}

/**
 * Opens the console's events on a phone and signs in.
 *
 * @param search - The address's search part.
 */
async function openPhone(search = ''): Promise<void> {
  render(
    <MemoryRouter initialEntries={[`/organizations/${SAMPLE_ORGANIZATION}/events${search}`]}>
      <App apiBaseUrl="http://api.test" fetch={createSampleFetch({ total: 20, apiKey: API_KEY })} />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
  fireEvent.click(screen.getByRole('button', { name: 'Open' }));
  await screen.findAllByRole('listitem', { hidden: true });
}

/** Opens the newest event and returns its sheet. */
function openNewest(): HTMLElement {
  fireEvent.click(within(screen.getAllByRole('listitem')[0]!).getByRole('button'));
  return screen.getByRole('dialog', { name: 'Open event' });
}

describe('on a phone', () => {
  beforeEach(() => {
    vi.stubGlobal('matchMedia', matchPhone);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('opens an event as a sheet and goes back to its row', async () => {
    await openPhone();
    const sheet = openNewest();
    expect(within(sheet).getByRole('heading', { name: 'issue.updated' })).toBeTruthy();
    fireEvent.click(within(sheet).getByRole('button', { name: 'Back to events' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    const row = within(screen.getAllByRole('listitem')[0]!).getByRole('button');
    await waitFor(() => {
      expect(document.activeElement).toBe(row);
    });
  });

  it('closes an open event with Escape', async () => {
    await openPhone();
    fireEvent.keyDown(openNewest(), { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens a linked event as a sheet', async () => {
    await openPhone('?event=7');
    const sheet = screen.getByRole('dialog', { name: 'Open event' });
    expect(await within(sheet).findByText('Event 7')).toBeTruthy();
  });

  it('closes the filters and returns to their button once they are applied', async () => {
    await openPhone();
    const trigger = screen.getByRole('button', { name: 'Filters' });
    trigger.focus();
    fireEvent.click(trigger);
    const sheet = screen.getByRole('dialog', { name: 'Filters' });
    fireEvent.change(within(sheet).getByLabelText(/^Actor/), { target: { value: 'user_nobody' } });
    fireEvent.click(within(sheet).getByRole('button', { name: 'Apply filters' }));
    const button = await screen.findByRole('button', { name: 'Filters (1)' });
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => {
      expect(document.activeElement).toBe(button);
    });
  });

  it('keeps the filters open when they do not make sense together', async () => {
    await openPhone();
    fireEvent.click(screen.getByRole('button', { name: 'Filters' }));
    fireEvent.change(screen.getByLabelText(/^Target ID/), { target: { value: 'iss_1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    expect(screen.getByText('Add the target type to filter by target ID.')).toBeTruthy();
  });

  it('leaves the filters closed when a link sets some', async () => {
    await openPhone('?action=issue.created');
    expect(screen.getByRole('button', { name: 'Filters (1)' })).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
