import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import { createSampleFetch, SAMPLE_ORGANIZATION } from './fixtures/sample-api';
import { ONE_PANE_QUERY } from './phone';
import { setCharacterShortcuts, SHORTCUTS_STORAGE_KEY } from './shortcuts';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/**
 * Opens the console's events and signs in.
 *
 * @param search - The address's search part.
 */
async function openEvents(search = ''): Promise<void> {
  render(
    <MemoryRouter initialEntries={[`/organizations/${SAMPLE_ORGANIZATION}/events${search}`]}>
      <App apiBaseUrl="http://api.test" fetch={createSampleFetch({ total: 20, apiKey: API_KEY })} />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
  fireEvent.click(screen.getByRole('button', { name: 'Open' }));
  await screen.findAllByRole('listitem');
}

/**
 * Presses a key where the focus is.
 *
 * @param key - The key.
 * @param held - The modifier keys held with it.
 */
function press(key: string, held: { ctrlKey?: boolean } = {}): void {
  fireEvent.keyDown(document.activeElement ?? document.body, { key, ...held });
}

/**
 * Reads which row has the focus.
 *
 * @returns Its place from the top, or -1 when none has.
 */
function focusedRow(): number {
  return screen
    .getAllByRole('listitem')
    .findIndex((row) => row.contains(document.activeElement) && row !== document.activeElement);
}

describe('keyboard shortcuts', () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    setCharacterShortcuts(true);
  });

  it('moves along the list with j and k, and stops at the top', async () => {
    await openEvents();
    press('j');
    expect(focusedRow()).toBe(0);
    press('j');
    press('j');
    expect(focusedRow()).toBe(2);
    press('k');
    expect(focusedRow()).toBe(1);
    press('k');
    press('k');
    expect(focusedRow()).toBe(0);
  });

  it('moves with the arrow keys only from a row, so they still scroll elsewhere', async () => {
    await openEvents();
    press('ArrowDown');
    expect(focusedRow()).toBe(-1);
    press('j');
    press('ArrowDown');
    expect(focusedRow()).toBe(1);
    press('ArrowUp');
    expect(focusedRow()).toBe(0);
  });

  it('goes on from the open event, and closes it with Escape from anywhere', async () => {
    await openEvents();
    fireEvent.click(within(screen.getAllByRole('listitem')[2]!).getByRole('button'));
    expect(screen.getByRole('complementary', { name: 'Open event' })).toBeTruthy();
    press('j');
    expect(focusedRow()).toBe(3);
    const scroll = vi.spyOn(document.activeElement!, 'scrollIntoView');
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(screen.queryByRole('complementary', { name: 'Open event' })).toBeNull();
    expect(focusedRow()).toBe(3);
    expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: 'nearest' });
  });

  it.each([
    { layout: 'beside the list', onePane: false, preventScroll: true },
    { layout: 'in place of the list', onePane: true, preventScroll: false },
  ])(
    'gives the focus back to the row of an event shown $layout',
    async ({ onePane, preventScroll }) => {
      await openEvents();
      const matchMedia = window.matchMedia.bind(window);
      vi.spyOn(window, 'matchMedia').mockImplementation((query) =>
        Object.defineProperty(matchMedia(query), 'matches', {
          value: onePane && query === ONE_PANE_QUERY,
        }),
      );
      const row = within(screen.getAllByRole('listitem')[2]!).getByRole('button');
      fireEvent.click(row);
      const focus = vi.spyOn(row, 'focus');
      press('Escape');
      expect(focusedRow()).toBe(2);
      expect(focus).toHaveBeenCalledExactlyOnceWith({ preventScroll });
    },
  );

  it('keeps the event open when Escape closes a dialog above it', async () => {
    await openEvents('?event=5');
    press('?');
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeTruthy();
    press('Escape');
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull();
    });
    expect(screen.getByRole('complementary', { name: 'Open event' })).toBeTruthy();
  });

  it('opens the filters with / and leaves typing in them alone', async () => {
    await openEvents();
    press('/');
    const actor = screen.getByLabelText('Actor ID');
    expect(document.activeElement).toBe(actor);
    press('j');
    press('?');
    expect(document.activeElement).toBe(actor);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('leaves key combinations to the browser', async () => {
    await openEvents();
    press('j', { ctrlKey: true });
    expect(focusedRow()).toBe(-1);
  });

  it('remembers when the single-key shortcuts are turned off', async () => {
    await openEvents();
    press('?');
    const single = screen.getByRole('switch', { name: 'Single-key shortcuts' });
    fireEvent.click(single);
    expect(single.getAttribute('aria-checked')).toBe('false');
    expect(localStorage.getItem(SHORTCUTS_STORAGE_KEY)).toBe('off');
    press('Escape');
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull();
    });
    press('j');
    press('?');
    expect(focusedRow()).toBe(-1);
    expect(screen.queryByRole('dialog')).toBeNull();
    within(screen.getAllByRole('listitem')[0]!).getByRole('button').focus();
    press('ArrowDown');
    expect(focusedRow()).toBe(1);
  });

  it('is listed from the key menu, and gives the focus back to it', async () => {
    await openEvents();
    const trigger = screen.getByRole('button', { name: /Console admin/ });
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false });
    fireEvent.click(screen.getByRole('menuitem', { name: 'Keyboard shortcuts' }));
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeTruthy();
    press('Escape');
    await waitFor(() => {
      expect(document.activeElement).toBe(trigger);
    });
  });

  it('does nothing before anyone signs in', () => {
    render(
      <MemoryRouter>
        <App apiBaseUrl="http://api.test" fetch={createSampleFetch({ total: 1 })} />
      </MemoryRouter>,
    );
    press('?');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('what a screen reader is told', () => {
  afterEach(cleanup);

  /**
   * Reads every live region.
   *
   * @returns What they say.
   */
  function announced(): string {
    return screen
      .getAllByRole('status')
      .flatMap((region) =>
        [...region.childNodes].filter(
          (node) => !(node instanceof Element && node.ariaHidden === 'true'),
        ),
      )
      .map((node) => node.textContent)
      .join(' ');
  }

  it('hears the whole result of an event check', async () => {
    await openEvents('?event=5');
    fireEvent.click(await screen.findByRole('button', { name: 'Check this event' }));
    await waitFor(() => {
      expect(announced()).toMatch(
        /Hash check passed\s*Your browser recomputed .* and it matches\. The Waxtrail server confirmed its link to event 4\./,
      );
    });
  });

  it('hears the result of a whole-chain check, not each step of it', async () => {
    await openEvents();
    fireEvent.click(await screen.findByRole('button', { name: 'Verify whole chain' }));
    expect(announced()).toContain('Checking the whole chain.');
    expect(announced()).not.toMatch(/Checked \d+ of/);
    await waitFor(() => {
      expect(announced()).toContain('Hash check passed. The Waxtrail server recomputed events 1');
    });
  });
});
