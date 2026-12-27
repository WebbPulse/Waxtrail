/**
 * One event in full. It takes only props, so the console and the embeddable
 * viewer share it.
 */

import { Badge, CopyButton } from '@webbpulse/ui';
import type { ReactNode } from 'react';

import type { AuditEvent } from '../api/schemas';
import { ChainCheck, type ChainCheckState } from './ChainCheck';
import { OutcomeBadge } from './EventList';
import {
  changedFields,
  formatInstant,
  formatNumber,
  formatValue,
  type TimeZoneChoice,
} from './format';

/** Props of {@link EventDetail}. */
export interface EventDetailProps {
  /** The event. */
  event: AuditEvent;
  /** Where the event's hash-chain check stands. */
  chain: ChainCheckState;
  /** Runs the check. */
  onCheck: () => void;
  /** The zone times are written in. */
  zone: TimeZoneChoice;
}

/** Props of {@link Fact}. */
interface FactProps {
  /** What the value is. */
  name: string;
  /** The value. */
  children: ReactNode;
}

/**
 * One named value.
 *
 * @param props - The name and value.
 * @returns The pair, for use inside a `dl`.
 */
function Fact({ name, children }: FactProps) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** Props of {@link Changes}. */
interface ChangesProps {
  /** The recorded state before the event. */
  before: unknown;
  /** The recorded state after the event. */
  after: unknown;
}

/**
 * The fields the event changed, old value above new.
 *
 * @param props - The two recorded states.
 * @returns The changes, or nothing when no field differs.
 */
function Changes({ before, after }: ChangesProps) {
  const changes = changedFields(before, after);
  if (changes.length === 0) {
    return null;
  }
  return (
    <section>
      <h3>Changes</h3>
      <dl className="wt-changes">
        {changes.map((change) => {
          const old = formatValue(change.before);
          const current = formatValue(change.after);
          return (
            <Fact key={change.field} name={change.field}>
              {old === null ? null : (
                <span>
                  <span className="wt-change-side">Before</span> <del>{old}</del>
                </span>
              )}
              {current === null ? null : (
                <span>
                  <span className="wt-change-side">After</span> <ins>{current}</ins>
                </span>
              )}
            </Fact>
          );
        })}
      </dl>
    </section>
  );
}

/**
 * Shows everything recorded about an event and whether it still verifies.
 *
 * @param props - The event and the state of its check.
 * @returns The detail.
 */
export function EventDetail({ event, chain, onCheck, zone }: EventDetailProps) {
  const { actor, target } = event;
  const context = Object.entries(event.context ?? {});
  return (
    <article className="wt-detail" aria-labelledby="wt-detail-title">
      <header>
        <p className="wt-detail-seq">Event {formatNumber(event.seq)}</p>
        <h2 id="wt-detail-title">{event.action}</h2>
        <p className="wt-detail-when">
          <time dateTime={event.occurred_at}>{formatInstant(event.occurred_at, zone)}</time>
          <OutcomeBadge outcome={event.outcome} />
          {event.dry_run ? <Badge variant="outline">Dry run</Badge> : null}
        </p>
        {zone === 'local' ? (
          <p className="wt-detail-utc">{formatInstant(event.occurred_at, 'utc')}</p>
        ) : null}
        {event.reason ? <p>{event.reason}</p> : null}
      </header>

      <section>
        <h3>Hash chain</h3>
        <ChainCheck event={event} state={chain} onCheck={onCheck} zone={zone} />
      </section>

      <section>
        <h3>Actor</h3>
        <dl className="wt-facts">
          {actor.name ? <Fact name="Name">{actor.name}</Fact> : null}
          <Fact name="ID">
            <code>{actor.id}</code>
          </Fact>
          <Fact name="Kind">{actor.kind}</Fact>
          {actor.ip ? (
            <Fact name="IP address">
              <code>{actor.ip}</code>
            </Fact>
          ) : null}
          {actor.source ? <Fact name="Source">{actor.source}</Fact> : null}
          {actor.amr?.length ? <Fact name="Signed in with">{actor.amr.join(', ')}</Fact> : null}
          {actor.credential ? (
            <Fact name="Credential">
              <code>{actor.credential.id}</code>
            </Fact>
          ) : null}
          {actor.on_behalf_of ? (
            <Fact name="On behalf of">{actor.on_behalf_of.name ?? actor.on_behalf_of.id}</Fact>
          ) : null}
          {actor.parent_id ? (
            <Fact name="Parent ID">
              <code>{actor.parent_id}</code>
            </Fact>
          ) : null}
        </dl>
      </section>

      {target ? (
        <section>
          <h3>Target</h3>
          <dl className="wt-facts">
            {target.label ? <Fact name="Label">{target.label}</Fact> : null}
            <Fact name="ID">
              <code>{target.id}</code>
            </Fact>
            <Fact name="Type">{target.type}</Fact>
            {target.version === undefined ? null : <Fact name="Version">{target.version}</Fact>}
          </dl>
        </section>
      ) : null}

      <Changes before={event.before} after={event.after} />

      {context.length > 0 ? (
        <section>
          <h3>Context</h3>
          <dl className="wt-facts">
            {context.map(([name, value]) => (
              <Fact key={name} name={name}>
                <code>{formatValue(value)}</code>
              </Fact>
            ))}
          </dl>
        </section>
      ) : null}

      {event.payload === undefined ? null : (
        <section>
          <h3>Payload</h3>
          <pre tabIndex={0} role="region" aria-label="Payload">
            {JSON.stringify(event.payload, null, 2)}
          </pre>
        </section>
      )}

      <section>
        <div className="wt-section-head">
          <h3>Full record</h3>
          <CopyButton value={JSON.stringify(event, null, 2)} subject="the event as JSON" />
        </div>
        <details>
          <summary>Show JSON</summary>
          <pre tabIndex={0} role="region" aria-label="Full record">
            {JSON.stringify(event, null, 2)}
          </pre>
        </details>
      </section>
    </article>
  );
}
