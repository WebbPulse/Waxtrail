/**
 * The top bar's menu about the key the console is signed in with.
 */

import { Badge, Button, Menu, MenuItem, MenuLabel, MenuSeparator } from '@webbpulse/ui';
import { useNavigate } from 'react-router-dom';

import { useSession } from '../session';
import { canChangeData, canManageKeys, KEYS_PATH } from './organizations';

/** Props of {@link KeyMenu}. */
export interface KeyMenuProps {
  /** The open organization, or null when none is. */
  organizationId: string | null;
}

/**
 * Names the key, its scopes and the open organization, and warns when the key
 * can do more than read. It never shows any part of the secret.
 *
 * @param props - The open organization.
 * @returns The menu and the button that opens it.
 */
export function KeyMenu({ organizationId }: KeyMenuProps) {
  const { identity, signOut } = useSession();
  const navigate = useNavigate();
  const name = identity.name === '' ? 'Unnamed key' : identity.name;
  const risky = canChangeData(identity);
  return (
    <Menu
      align="end"
      label="API key"
      className="wt-key-menu"
      trigger={
        <Button variant="ghost" size="sm" className="wt-key-trigger">
          <span className="wt-key-label">{name}</span>
          {risky ? <Badge variant="warning">Can write</Badge> : null}
        </Button>
      }
    >
      <MenuLabel>Signed in with {name}</MenuLabel>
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
      <MenuItem onSelect={signOut}>Sign out</MenuItem>
    </Menu>
  );
}
