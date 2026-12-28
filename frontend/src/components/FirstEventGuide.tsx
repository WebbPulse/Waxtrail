/**
 * The first-run guide: create a key, send an event, and watch it arrive.
 */

import { usePolledQuery } from '@webbpulse/api-client/react';
import { Button, CopyButton, Spinner, Tabs, useToast } from '@webbpulse/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, Navigate } from 'react-router-dom';

import { ScopeSchema, type MintedKey } from '../api/schemas';
import { useSession } from '../session';
import { firstEventSnippets, KEY_COMMAND } from './first-event';
import { CreateKeyDialog, SecretDialog } from './KeyDialogs';
import { ACCOUNT_ORGANIZATION, canManageKeys, eventsPath, REFERENCE_PATH } from './organizations';

/** How often the guide looks for the first event, in milliseconds. */
const LOOK_AGAIN_MS = 5_000;

/** The scope a service that records events needs, where the session's key may give it. */
const INGEST_SCOPE = ScopeSchema.enum['events:write'];

/** Props of {@link CodeBlock}. */
interface CodeBlockProps {
  /** The block's accessible name. */
  label: string;
  /** What to show. */
  code: string;
  /** What the copy button copies, in a word or two. */
  subject: string;
}

/**
 * Shows code that scrolls on its own, with a button to copy it.
 *
 * @param props - The code and its names.
 * @returns The block.
 */
function CodeBlock({ label, code, subject }: CodeBlockProps) {
  return (
    <div className="wt-code">
      <pre tabIndex={0} role="region" aria-label={label}>
        {code}
      </pre>
      <CopyButton value={code} subject={subject} variant="outline" size="sm" />
    </div>
  );
}

/** Props of {@link KeyStep}. */
interface KeyStepProps {
  /** The key created here, if any. */
  minted: MintedKey | null;
  /** Opens the dialog that creates a key. */
  onCreate: () => void;
}

/**
 * Asks for a key that may send events, creating one if the reader can. An account
 * that manages keys may grant any scope; a key only those it holds.
 *
 * @param props - The key created so far and the handler.
 * @returns The step.
 */
function KeyStep({ minted, onCreate }: KeyStepProps) {
  const { account, identity } = useSession();
  const canCreate =
    canManageKeys(identity) && (account !== null || identity.scopes.includes(INGEST_SCOPE));
  return (
    <li>
      <h3>Put an ingest key in your terminal</h3>
      {minted !== null ? null : canCreate ? (
        <>
          <p>
            Create a key that can only send events, or use one you have that holds{' '}
            <code>events:write</code>.
          </p>
          <Button size="sm" onClick={onCreate}>
            Create an ingest key
          </Button>
        </>
      ) : (
        <p>
          Use a key that holds <code>events:write</code>.{' '}
          {account ? 'Your account' : 'The key you signed in with'} cannot create one.
        </p>
      )}
      <p>The command asks for the key without showing it or saving it in your shell history.</p>
      <CodeBlock label="Command that sets the key" code={KEY_COMMAND} subject="key command" />
      {minted !== null ? (
        <>
          <p>
            Run it, then copy your new key and paste it at the prompt. The key is gone from this
            page once you leave or reload it.
          </p>
          <CopyButton value={minted.secret} subject="new key" variant="outline" size="sm" />
        </>
      ) : null}
    </li>
  );
}

/** Props of {@link FirstEventGuide}. */
export interface FirstEventGuideProps {
  /** True when the account has recorded changes to its keys, but no other event. */
  hasAccountTrail: boolean;
}

/**
 * Walks an account without events to its first one, looking for it as it goes.
 * A key created here lives only in this component's state.
 *
 * @param props - What the account has already.
 * @returns The guide.
 */
export function FirstEventGuide({ hasAccountTrail }: FirstEventGuideProps) {
  const { api, id, refreshIdentity } = useSession();
  const [minted, setMinted] = useState<MintedKey | null>(null);
  const [dialog, setDialog] = useState<'create' | 'secret' | null>(null);
  const { error } = usePolledQuery(
    async () => {
      await refreshIdentity();
      return true;
    },
    {
      queryKey: ['first-event', id],
      enabled: dialog === null,
      intervalMs: LOOK_AGAIN_MS,
      refetchOnFocus: 'always',
      refetchOnVisible: 'always',
    },
  );

  return (
    <section className="wt-organizations wt-first-event">
      <h2>No events yet</h2>
      <p>Send your first event. This page opens it as soon as it arrives.</p>
      <ol>
        <KeyStep
          minted={minted}
          onCreate={() => {
            setDialog('create');
          }}
        />
        <li>
          <h3>Send an event from the same terminal</h3>
          <Tabs
            label="Language"
            tabs={firstEventSnippets(window.location.origin).map(({ value, label, code }) => ({
              value,
              label,
              content: (
                <CodeBlock
                  label={`Request that sends an event, in ${label}`}
                  code={code}
                  subject="request"
                />
              ),
            }))}
          />
          <p>
            The{' '}
            <a href={REFERENCE_PATH} target="_blank" rel="noreferrer">
              API reference (opens a new tab)
            </a>{' '}
            lists every field an event can have.
          </p>
        </li>
      </ol>
      <p role="status" className="wt-first-event-wait">
        {error ? (
          'Could not look for the event. Trying again.'
        ) : (
          <>
            <Spinner size="sm" decorative /> Waiting for the first event
          </>
        )}
      </p>
      {hasAccountTrail ? (
        <p>
          Changes to your API keys are recorded already.{' '}
          <Link to={eventsPath(ACCOUNT_ORGANIZATION)}>See them</Link>
        </p>
      ) : null}
      {dialog === 'create' ? (
        <CreateKeyDialog
          scopes={[INGEST_SCOPE]}
          onClose={() => {
            setDialog(null);
          }}
          onCreate={async (key) => {
            setMinted(await api.createKey(key));
            setDialog('secret');
          }}
        />
      ) : null}
      {dialog === 'secret' && minted !== null ? (
        <SecretDialog
          minted={minted}
          onDone={() => {
            setDialog(null);
          }}
        />
      ) : null}
    </section>
  );
}

/** Props of {@link FirstEventArrival}. */
export interface FirstEventArrivalProps {
  /** The organization the first event went to. */
  organizationId: string;
}

/**
 * Says that the first event arrived, and opens it.
 *
 * @param props - The organization.
 * @returns The redirect.
 */
export function FirstEventArrival({ organizationId }: FirstEventArrivalProps) {
  const { show } = useToast();
  const announced = useRef(false);
  useEffect(() => {
    if (!announced.current) {
      announced.current = true;
      show('Your first event arrived', {
        tone: 'success',
        description: `It is sealed into the chain of ${organizationId}.`,
      });
    }
  }, [organizationId, show]);
  return <Navigate to={eventsPath(organizationId)} replace />;
}
