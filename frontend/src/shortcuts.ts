/**
 * Keyboard shortcuts. The ones that are a single character can be turned off,
 * since dictation software types characters a person never meant as commands.
 */

import { useEffect, useSyncExternalStore } from 'react';

/** Where the choice is stored. Only an opt out is. */
export const SHORTCUTS_STORAGE_KEY = 'waxtrail.shortcuts';

/** What a shortcut runs. It returns false when it had nothing to do. */
type Shortcut = () => boolean;

/** Every key that can be a shortcut. */
type ShortcutKey = 'j' | 'k' | '/' | '?' | 'ArrowDown' | 'ArrowUp' | 'Escape';

/** Where a key already means something else, so no shortcut runs. */
const OWN_KEYS =
  'input, textarea, select, [contenteditable], [role="combobox"], [role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"]';

/** Everything that wants to know when the choice changes. */
const listeners = new Set<() => void>();

/**
 * Reads the stored choice.
 *
 * @returns False when it was turned off.
 */
function readStored(): boolean {
  try {
    return localStorage.getItem(SHORTCUTS_STORAGE_KEY) !== 'off';
  } catch {
    return true;
  }
}

let charactersOn = readStored();

/**
 * Turns the single character shortcuts on or off, and remembers it.
 *
 * @param on - Whether they work.
 */
export function setCharacterShortcuts(on: boolean): void {
  charactersOn = on;
  for (const listener of listeners) {
    listener();
  }
  try {
    if (on) {
      localStorage.removeItem(SHORTCUTS_STORAGE_KEY);
    } else {
      localStorage.setItem(SHORTCUTS_STORAGE_KEY, 'off');
    }
  } catch {
    return;
  }
}

/**
 * Listens for the choice changing.
 *
 * @param onChange - Called each time it does.
 * @returns The function that stops listening.
 */
function subscribe(onChange: () => void): () => void {
  listeners.add(onChange);
  return () => {
    listeners.delete(onChange);
  };
}

/**
 * Follows whether the single character shortcuts work.
 *
 * @returns True when they do.
 */
export function useCharacterShortcuts(): boolean {
  return useSyncExternalStore(subscribe, () => charactersOn);
}

/**
 * Runs shortcuts wherever the focus is, except in a field, a menu or a dialog.
 *
 * @param shortcuts - What each key runs.
 */
export function useShortcuts(shortcuts: Partial<Record<ShortcutKey, Shortcut>>): void {
  useEffect(() => {
    const byKey = new Map<string, Shortcut>(Object.entries(shortcuts));

    /**
     * Runs the shortcut a key press stands for.
     *
     * @param event - The key press.
     */
    function press(event: KeyboardEvent): void {
      const run = byKey.get(event.key);
      const elsewhere = event.target instanceof Element && event.target.closest(OWN_KEYS) !== null;
      const combined = event.ctrlKey || event.metaKey || event.altKey;
      const off = event.key.length === 1 && !charactersOn;
      if (run && !event.defaultPrevented && !elsewhere && !combined && !off && run()) {
        event.preventDefault();
      }
    }

    document.addEventListener('keydown', press);
    return () => {
      document.removeEventListener('keydown', press);
    };
  }, [shortcuts]);
}
