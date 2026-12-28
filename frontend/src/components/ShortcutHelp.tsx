/**
 * The list of keyboard shortcuts, and the switch that turns the single
 * character ones off.
 */

import { Dialog, Switch } from '@webbpulse/ui';
import { Fragment, useId } from 'react';

import { setCharacterShortcuts, useCharacterShortcuts } from '../shortcuts';

/** One shortcut as the help lists it. */
interface ListedShortcut {
  /** The keys, any of which works. */
  keys: readonly string[];
  /** What they do. */
  does: string;
}

const SHORTCUTS: readonly ListedShortcut[] = [
  { keys: ['j', '↓'], does: 'Next event' },
  { keys: ['k', '↑'], does: 'Previous event' },
  { keys: ['Enter'], does: 'Open the event' },
  { keys: ['Esc'], does: 'Close the event' },
  { keys: ['/'], does: 'Go to the filters' },
  { keys: ['?'], does: 'Show this list' },
];

/** What a screen reader says for a key drawn as a symbol. */
const SPOKEN: Record<string, string> = {
  '↓': 'Down arrow',
  '↑': 'Up arrow',
  Esc: 'Escape',
  '/': 'Slash',
  '?': 'Question mark',
};

/** Props of {@link ShortcutHelp}. */
export interface ShortcutHelpProps {
  /** Whether the help is open. */
  open: boolean;
  /** Called when a person closes it. */
  onClose: () => void;
}

/**
 * Lists the shortcuts in a dialog.
 *
 * @param props - Whether it is open and the close handler.
 * @returns The dialog.
 */
export function ShortcutHelp({ open, onClose }: ShortcutHelpProps) {
  const on = useCharacterShortcuts();
  const control = useId();
  const note = useId();
  return (
    <Dialog open={open} onOpenChange={onClose} size="sm" title="Keyboard shortcuts">
      <dl className="wt-shortcuts">
        {SHORTCUTS.map(({ keys, does }) => (
          <div key={does}>
            <dt>
              {keys.map((key, index) => (
                <Fragment key={key}>
                  {index > 0 ? ' or ' : null}
                  <kbd>
                    {key in SPOKEN ? (
                      <>
                        <span aria-hidden="true">{key}</span>
                        <span className="wt-visually-hidden">{SPOKEN[key]}</span>
                      </>
                    ) : (
                      key
                    )}
                  </kbd>
                </Fragment>
              ))}
            </dt>
            <dd>{does}</dd>
          </div>
        ))}
      </dl>
      <div className="wt-shortcut-switch">
        <div>
          <label htmlFor={control}>Single-key shortcuts</label>
          <p id={note}>
            Turns j, k, / and ? on or off in this browser. The arrow keys, Enter and Esc always
            work.
          </p>
        </div>
        <Switch
          id={control}
          aria-describedby={note}
          checked={on}
          onCheckedChange={setCharacterShortcuts}
        />
      </div>
    </Dialog>
  );
}
