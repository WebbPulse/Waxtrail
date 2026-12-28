/**
 * The keys page: the tenant's API keys, and creating, rotating and revoking them.
 */

import { useAllPages, useMutationWithRefetch } from '@webbpulse/api-client/react';
import { Badge, Button, EmptyState, LoadError, SkeletonRows } from '@webbpulse/ui';
import { useState } from 'react';
import { Link } from 'react-router-dom';

import { explain, hasStatus } from '../api/errors';
import type { ApiKey, MintedKey } from '../api/schemas';
import { useSession } from '../session';
import { formatInstant, formatNumber, type TimeZoneChoice } from '../viewer/format';
import { useTimeZoneChoice } from '../zone';
import { CreateKeyDialog, RevokeKeyDialog, RotateKeyDialog, SecretDialog } from './KeyDialogs';
import {
  describeCreator,
  findOwnKey,
  grantableScopes,
  keyLabel,
  keyStatus,
  sortKeys,
  type KeyStatus,
} from './keys';
import { REFERENCE_PATH } from './organizations';
import { useNow } from './use-now';

/** Which dialog is open. */
type OpenDialog =
  | { kind: 'create' }
  | { kind: 'rotate'; key: ApiKey }
  | { kind: 'revoke'; key: ApiKey }
  | { kind: 'secret'; minted: MintedKey };

/** Props of {@link KeyRow}. */
interface KeyRowProps {
  /** The key. */
  apiKey: ApiKey;
  /** Who created it, as the words that follow "Created". */
  creator: string;
  /** True when the reader is signed in with this key. */
  isOwn: boolean;
  /** Whether it still works. */
  status: KeyStatus;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
  /** Opens a dialog about this key. */
  onChange: (kind: 'rotate' | 'revoke') => void;
}

/**
 * Shows one key and, while it works, what can be done to it.
 *
 * @param props - The key, the zone and the handler.
 * @returns The row.
 */
function KeyRow({ apiKey, creator, isOwn, status, zone, onChange }: KeyRowProps) {
  const label = keyLabel(apiKey);
  return (
    <li data-status={status}>
      <p className="wt-key-name">
        {label}
        {isOwn ? <Badge variant="info">Signed in with this key</Badge> : null}
        {status === 'active' ? null : <Badge>{status === 'revoked' ? 'Revoked' : 'Expired'}</Badge>}
      </p>
      <p className="wt-key-facts">
        <code>{apiKey.prefix}…</code>
        <span>{apiKey.scopes.join(', ')}</span>
        <span>
          Created {formatInstant(apiKey.created_at, zone)} {creator}
        </span>
        <span>
          {apiKey.last_used_at === ''
            ? 'Never used'
            : `Last used ${formatInstant(apiKey.last_used_at, zone)}`}
        </span>
        {status === 'revoked' ? (
          <span>Revoked {formatInstant(apiKey.revoked_at, zone)}</span>
        ) : apiKey.expires_at === null ? null : (
          <span>
            {status === 'expired' ? 'Expired' : 'Expires'} {formatInstant(apiKey.expires_at, zone)}
          </span>
        )}
      </p>
      {status === 'active' ? (
        <div className="wt-key-actions">
          <Button
            variant="ghost"
            size="sm"
            aria-label={`Rotate ${label}`}
            onClick={() => {
              onChange('rotate');
            }}
          >
            Rotate
          </Button>
          <Button
            variant="ghost"
            size="sm"
            aria-label={`Revoke ${label}`}
            onClick={() => {
              onChange('revoke');
            }}
          >
            Revoke
          </Button>
        </div>
      ) : null}
    </li>
  );
}

/**
 * Lists the tenant's keys and changes them. A new secret lives only in the open
 * dialog's state, and is dropped when it closes.
 *
 * @returns The page.
 */
export function KeysPage() {
  const { account, api, id, identity, isOwnPrefix } = useSession();
  const [zone] = useTimeZoneChoice();
  const [dialog, setDialog] = useState<OpenDialog | null>(null);
  const queryKey = ['keys', id];
  const {
    items: data,
    error,
    refetch,
  } = useAllPages<ApiKey>({ reason: 'completeness-critical', queryKey, fetchPage: api.listKeys });
  const create = useMutationWithRefetch(api.createKey, queryKey);
  const rotate = useMutationWithRefetch(api.rotateKey, queryKey);
  const revoke = useMutationWithRefetch(api.revokeKey, queryKey);
  const refused = hasStatus(error, 403);
  const now = useNow();
  const own = data ? findOwnKey(data, isOwnPrefix, now) : null;
  const working = (data ?? []).filter((key) => keyStatus(key, now) === 'active').length;

  /**
   * Closes one dialog. A confirmation reports that it closed after its key's
   * secret has already taken its place, and must not close the secret.
   *
   * @param kind - The dialog to close.
   */
  function close(kind: OpenDialog['kind']): void {
    setDialog((current) => (current?.kind === kind ? null : current));
  }

  return (
    <div className="wt-keys-page">
      <header className="wt-page-head">
        <h2>API keys</h2>
        {data && !refused ? (
          <>
            <span className="wt-keys-note">
              {formatNumber(working)} active of {formatNumber(data.length)}
            </span>
            <Button
              size="sm"
              onClick={() => {
                setDialog({ kind: 'create' });
              }}
            >
              Create key
            </Button>
          </>
        ) : null}
      </header>
      {refused ? (
        <EmptyState
          title={`${account ? 'Your account' : 'This key'} cannot manage API keys`}
          message={
            account
              ? 'Ask an owner of your organization for a role that can.'
              : 'Sign in with a key that has the org:manage scope to see and change keys.'
          }
        />
      ) : (
        <>
          <p className="wt-keys-note">
            These keys work for every organization in your account. Creating, rotating and revoking
            a key is recorded in the audit trail of the organization <code>waxtrail</code>.{' '}
            <Link to={REFERENCE_PATH}>See what a key can call</Link>
          </p>
          {error ? (
            <LoadError
              message={explain(error, 'The keys could not be loaded.')}
              onRetry={refetch}
            />
          ) : null}
          {data === null && !error ? <SkeletonRows count={4} label="Loading API keys" /> : null}
          {data ? (
            <ul className="wt-keys" aria-label="API keys">
              {sortKeys(data, now).map((key) => (
                <KeyRow
                  key={key.key_id}
                  apiKey={key}
                  creator={describeCreator(key, data, identity.key_id)}
                  isOwn={key === own}
                  status={keyStatus(key, now)}
                  zone={zone}
                  onChange={(kind) => {
                    setDialog({ kind, key });
                  }}
                />
              ))}
            </ul>
          ) : null}
        </>
      )}
      {dialog?.kind === 'create' ? (
        <CreateKeyDialog
          scopes={grantableScopes(own)}
          onClose={() => {
            close('create');
          }}
          onCreate={async (key) => {
            setDialog({ kind: 'secret', minted: await create.mutate(key) });
          }}
        />
      ) : null}
      {dialog?.kind === 'rotate' ? (
        <RotateKeyDialog
          apiKey={dialog.key}
          isOwn={dialog.key.key_id === own?.key_id}
          onClose={() => {
            close('rotate');
          }}
          onConfirm={async (graceSeconds) => {
            setDialog({
              kind: 'secret',
              minted: await rotate.mutate(dialog.key.key_id, graceSeconds),
            });
          }}
        />
      ) : null}
      {dialog?.kind === 'revoke' ? (
        <RevokeKeyDialog
          apiKey={dialog.key}
          isOwn={dialog.key.key_id === own?.key_id}
          onClose={() => {
            close('revoke');
          }}
          onConfirm={async () => {
            await revoke.mutate(dialog.key.key_id);
          }}
        />
      ) : null}
      {dialog?.kind === 'secret' ? (
        <SecretDialog
          minted={dialog.minted}
          onDone={() => {
            close('secret');
          }}
        />
      ) : null}
    </div>
  );
}
