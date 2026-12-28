/**
 * The top bar's menu about who the console is signed in as.
 */

import { Badge, Button, Menu, MenuItem, MenuLabel, MenuSeparator } from '@webbpulse/ui';
import type { Ref } from 'react';
import { useNavigate } from 'react-router-dom';

import { useSession } from '../session';
import { canChangeData, canManageKeys, KEYS_PATH } from './organizations';

/** Props of {@link KeyMenu}. */
export interface KeyMenuProps {
  /** The open organization, or null when none is. */
  organizationId: string | null;
  /** Opens the list of keyboard shortcuts. */
  onShowShortcuts: () => void;
  /** Points at the button that opens the menu. */
  triggerRef: Ref<HTMLButtonElement>;
}

/**
 * Names the key or the account, its scopes and the open organization, and warns when the key
 * can do more than read. It never shows any part of the secret.
 *
 * @param props - The open organization and the shortcuts handler.
 * @returns The menu and the button that opens it.
 */
export function KeyMenu({ organizationId, onShowShortcuts, triggerRef }: KeyMenuProps) {
  const { account, identity, signOut } = useSession();
  const navigate = useNavigate();
  const name = account
    ? (account.email ?? 'Your account')
    : identity.name === ''
      ? 'Unnamed key'
      : identity.name;
  const risky = account === null && canChangeData(identity);
  return (
    <Menu
      align="end"
      label={account ? 'Account' : 'API key'}
      className="wt-key-menu"
      trigger={
        <Button ref={triggerRef} variant="ghost" size="sm" className="wt-key-trigger">
          <span className="wt-key-label">{name}</span>
          {risky ? <Badge variant="warning">Can write</Badge> : null}
        </Button>
      }
    >
      <MenuLabel>
        Signed in {account ? 'as' : 'with'} {name}
      </MenuLabel>
      <MenuLabel>Scopes: {identity.scopes.join(', ')}</MenuLabel>
      {organizationId === null ? null : <MenuLabel>Organization: {organizationId}</MenuLabel>}
      {risky ? (
        <MenuLabel className="wt-key-warning">
          This key can change data. For browsing, use a read-only key with only events:read.
        </MenuLabel>
      ) : null}
      <MenuSeparator />
      {risky && canManageKeys(identity) ? (
        <MenuItem
          onSelect={() => {
            void navigate(KEYS_PATH);
          }}
        >
          Create a read-only key
        </MenuItem>
      ) : null}
      <MenuItem onSelect={onShowShortcuts}>Keyboard shortcuts</MenuItem>
      <MenuItem onSelect={signOut}>Sign out</MenuItem>
    </Menu>
  );
}
