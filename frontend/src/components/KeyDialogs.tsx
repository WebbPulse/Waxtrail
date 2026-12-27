/**
 * The dialogs of the keys screen: create, rotate, revoke, and the secret shown once.
 */

import {
  Button,
  Checkbox,
  ConfirmDialog,
  CopyButton,
  Dialog,
  Field,
  Input,
  Select,
} from '@webbpulse/ui';
import { useId, useState, type FormEvent } from 'react';

import type { ApiKey, MintedKey, Scope } from '../api/schemas';
import type { NewKey } from '../api/waxtrail';
import { expiryAfter, explainKeyChange, keyLabel, SCOPE_MEANINGS } from './keys';

/** The longest key name the API takes. */
const NAME_MAX_LENGTH = 200;

/** How long a new key can last, in days. Zero is no end. */
const LIFETIMES = [
  { value: '0', label: 'No expiry' },
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
  { value: '365', label: '1 year' },
];

/** How long a replaced key keeps working, in seconds. */
const GRACE_PERIODS = [
  { value: '0', label: 'Stop at once' },
  { value: '3600', label: '1 hour' },
  { value: '86400', label: '1 day' },
  { value: '604800', label: '7 days' },
];

/** Props of {@link CreateKeyDialog}. */
export interface CreateKeyDialogProps {
  /** The scopes the reader may give. */
  scopes: readonly Scope[];
  /** Creates the key and takes over once it exists. */
  onCreate: (key: NewKey) => Promise<void>;
  /** Called when the reader backs out. */
  onClose: () => void;
}

/**
 * Asks for a new key's name, scopes and lifetime.
 *
 * @param props - The scopes on offer and the handlers.
 * @returns The dialog.
 */
export function CreateKeyDialog({ scopes, onCreate, onClose }: CreateKeyDialogProps) {
  const formId = useId();
  const [name, setName] = useState('');
  const [chosen, setChosen] = useState<readonly Scope[]>(
    scopes.includes('events:write') ? ['events:write'] : [],
  );
  const [days, setDays] = useState('0');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  /**
   * Creates the key.
   *
   * @param event - The form's submit event.
   */
  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (chosen.length === 0) {
      setError('Choose at least one scope.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onCreate({
        name: name.trim(),
        scopes: chosen,
        expiresAt: expiryAfter(Number(days), Date.now()),
      });
    } catch (failure) {
      setBusy(false);
      setError(
        explainKeyChange(
          failure,
          'No answer came back, so the key may exist without its secret. Look for it in the list and revoke it before trying again.',
        ),
      );
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) {
          onClose();
        }
      }}
      title="Create an API key"
      description="Give it only the scopes it needs."
      footer={
        <>
          <Button variant="outline" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form={formId} loading={busy}>
            Create key
          </Button>
        </>
      }
    >
      <form
        id={formId}
        className="wt-dialog-form"
        onSubmit={(event) => {
          void submit(event);
        }}
      >
        <Field label="Name" required hint="Where the key will be used, such as Production ingest.">
          {(control) => (
            <Input
              {...control}
              required
              autoComplete="off"
              maxLength={NAME_MAX_LENGTH}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          )}
        </Field>
        <fieldset className="wt-scopes">
          <legend>Scopes</legend>
          {scopes.map((scope) => (
            <div key={scope} className="wt-scope">
              <Checkbox
                id={`${formId}-${scope}`}
                aria-describedby={`${formId}-${scope}-meaning`}
                checked={chosen.includes(scope)}
                onCheckedChange={(checked) => {
                  setChosen(
                    checked === true
                      ? [...chosen, scope]
                      : chosen.filter((candidate) => candidate !== scope),
                  );
                }}
              />
              <label htmlFor={`${formId}-${scope}`}>
                <code>{scope}</code>
              </label>
              <span id={`${formId}-${scope}-meaning`}>{SCOPE_MEANINGS[scope]}</span>
            </div>
          ))}
        </fieldset>
        <Field label="Expires after">
          {(control) => (
            <Select {...control} options={LIFETIMES} value={days} onValueChange={setDays} />
          )}
        </Field>
        {error ? (
          <p className="wt-dialog-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Dialog>
  );
}

/** Props of {@link RotateKeyDialog} and {@link RevokeKeyDialog}. */
export interface KeyChangeDialogProps<Args extends unknown[]> {
  /** The key to change. */
  apiKey: ApiKey;
  /** True when the reader is signed in with this key. */
  isOwn: boolean;
  /** Makes the change and takes over once it is done. */
  onConfirm: (...args: Args) => Promise<void>;
  /** Called when the reader backs out. */
  onClose: () => void;
}

/**
 * Asks how long the old key keeps working, then replaces it.
 *
 * @param props - The key and the handlers.
 * @returns The dialog.
 */
export function RotateKeyDialog({
  apiKey,
  isOwn,
  onConfirm,
  onClose,
}: KeyChangeDialogProps<[graceSeconds: number]>) {
  const [grace, setGrace] = useState('86400');
  const [error, setError] = useState<string | null>(null);

  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
      title={`Rotate ${keyLabel(apiKey)}?`}
      confirmLabel="Rotate key"
      error={error}
      onConfirm={async () => {
        setError(null);
        try {
          await onConfirm(Number(grace));
        } catch (failure) {
          setError(
            explainKeyChange(
              failure,
              'No answer came back, so a replacement may exist without its secret. Look for it in the list and revoke it before trying again.',
            ),
          );
          throw failure;
        }
      }}
    >
      <div className="wt-dialog-form">
        <p>You get a new key with the same name, scopes and expiry.</p>
        <Field label="The old key keeps working for">
          {(control) => (
            <Select {...control} options={GRACE_PERIODS} value={grace} onValueChange={setGrace} />
          )}
        </Field>
        {isOwn ? (
          <p>You are signed in with this key. When it stops working, sign in with the new one.</p>
        ) : null}
      </div>
    </ConfirmDialog>
  );
}

/**
 * Confirms a revocation, naming what else it takes down.
 *
 * @param props - The key and the handlers.
 * @returns The dialog.
 */
export function RevokeKeyDialog({ apiKey, isOwn, onConfirm, onClose }: KeyChangeDialogProps<[]>) {
  const [error, setError] = useState<string | null>(null);

  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
      variant="destructive"
      title={`Revoke ${keyLabel(apiKey)}?`}
      confirmLabel="Revoke key"
      error={error}
      onConfirm={async () => {
        setError(null);
        try {
          await onConfirm();
        } catch (failure) {
          setError(
            explainKeyChange(
              failure,
              'No answer came back. Reload the list to see whether it was revoked.',
            ),
          );
          throw failure;
        }
      }}
    >
      <div className="wt-dialog-form">
        <p>
          It stops working at once and cannot be restored. Every key created with it is revoked too.
        </p>
        {isOwn ? <p>You are signed in with this key, so this signs you out.</p> : null}
      </div>
    </ConfirmDialog>
  );
}

/** Props of {@link SecretDialog}. */
export interface SecretDialogProps {
  /** The new key and its secret. */
  minted: MintedKey;
  /** Called when the reader is done, after which the secret is gone. */
  onDone: () => void;
}

/**
 * Shows a new key's secret once. Only its button closes it, so a stray click or
 * Escape cannot lose the secret.
 *
 * @param props - The key and the handler.
 * @returns The dialog.
 */
export function SecretDialog({ minted, onDone }: SecretDialogProps) {
  return (
    <Dialog
      open
      hideClose
      title="Copy your new key"
      description="You will not see this again. Store it somewhere safe before you close this."
      footer={<Button onClick={onDone}>I have stored it</Button>}
    >
      <div className="wt-secret">
        <code>{minted.secret}</code>
        <CopyButton value={minted.secret} subject="API key" />
      </div>
    </Dialog>
  );
}
