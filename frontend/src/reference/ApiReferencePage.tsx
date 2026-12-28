/**
 * The public API reference: every route a customer can call, read from the
 * file the API's own code generates.
 */

import { LoadError, SkeletonRows } from '@webbpulse/ui';
import { Fragment, useEffect, useState } from 'react';

import { ONE_PANE_QUERY } from '../phone';
import {
  limits,
  loadReference,
  objectsIn,
  sections,
  typeName,
  type Reference,
  type Route,
  type SchemaNode,
  type Schemas,
  type Section,
} from './schema';

/** Props of {@link Prose}. */
interface ProseProps {
  /** Text with `code` in backticks and blank lines between paragraphs. */
  text: string;
}

/**
 * Shows a description from the reference.
 *
 * @param props - The text.
 * @returns The paragraphs.
 */
function Prose({ text }: ProseProps) {
  return text
    .split('\n\n')
    .map((paragraph) => (
      <p key={paragraph}>
        {paragraph
          .split('`')
          .map((part, index) =>
            index % 2 === 1 ? (
              <code key={index}>{part}</code>
            ) : (
              <Fragment key={index}>{part}</Fragment>
            ),
          )}
      </p>
    ));
}

/** Props of {@link Fields}. */
interface FieldsProps {
  /** The object. */
  node: SchemaNode;
  /** The named schemas. */
  schemas: Schemas;
  /** Whether the reader sends the object or receives it. */
  use: 'sent' | 'received';
}

/**
 * Says whether a field is there. An answer's field that falls back to a value
 * is always set; one that falls back to nothing is null or left out.
 *
 * @param field - The field's schema.
 * @param isRequired - Whether its object requires it.
 * @param use - Whether the reader sends the object or receives it.
 * @returns The words, or null when there is nothing to say.
 */
function presenceOf(field: SchemaNode, isRequired: boolean, use: FieldsProps['use']) {
  if (use === 'sent') {
    return isRequired ? 'required' : 'optional';
  }
  return isRequired || (field.default ?? null) !== null ? null : 'not always set';
}

/**
 * Lists an object's fields.
 *
 * @param props - The object.
 * @returns The list.
 */
function Fields({ node, schemas, use }: FieldsProps) {
  const required = new Set(node.required);
  return (
    <dl className="wt-reference-fields">
      {Object.entries(node.properties ?? {}).map(([name, field]) => (
        <Field
          key={name}
          name={name}
          node={field}
          description={field.description}
          presence={presenceOf(field, required.has(name), use)}
          schemas={schemas}
          use={use}
        />
      ))}
    </dl>
  );
}

/** Props of {@link Field}. */
interface FieldProps extends FieldsProps {
  /** The field's or parameter's name. */
  name: string;
  /** What it means. */
  description: string | undefined;
  /** What to say about whether it is there. */
  presence: string | null;
}

/**
 * Shows one field: its type, its limits and the fields inside it.
 *
 * @param props - The field.
 * @returns The definition.
 */
function Field({ name, node, description, presence, schemas, use }: FieldProps) {
  const { sizes, values, pattern, fallback } = limits(node, schemas);
  return (
    <div>
      <dt>
        <code>{name}</code>
        <span>{typeName(node, schemas)}</span>
        {presence === null ? null : <span>{presence}</span>}
      </dt>
      <dd>
        {description === undefined ? null : <Prose text={description} />}
        {values.length > 0 ? (
          <p className="wt-reference-limit">
            {values.length === 1 ? 'Always ' : 'One of '}
            {values.map((value, index) => (
              <Fragment key={value}>
                {index > 0 ? ', ' : null}
                <code>{value}</code>
              </Fragment>
            ))}
          </p>
        ) : null}
        {sizes.map((size) => (
          <p key={size} className="wt-reference-limit">
            {size}
          </p>
        ))}
        {pattern === null ? null : (
          <p className="wt-reference-limit">
            Matches <code>{pattern}</code>
          </p>
        )}
        {fallback === null || use === 'received' ? null : (
          <p className="wt-reference-limit">
            Default <code>{fallback}</code>
          </p>
        )}
        {objectsIn(node, schemas).map((object, index) => (
          <details key={index}>
            <summary>
              Fields of <code>{name}</code>
            </summary>
            <Fields node={object} schemas={schemas} use={use} />
          </details>
        ))}
      </dd>
    </div>
  );
}

/** Props of {@link Access}. */
interface AccessProps {
  /** The route's security, as the reference states it. */
  security: Route['operation']['security'];
}

/**
 * Says what a caller must present.
 *
 * @param props - The route's security.
 * @returns The sentence.
 */
function Access({ security }: AccessProps) {
  const [needed] = security;
  if (!needed) {
    return <p>Needs no key.</p>;
  }
  if (needed.bearer.length === 0) {
    return <p>Any working key can call this.</p>;
  }
  return (
    <p>
      Needs a key with <code>{needed.bearer.join(', ')}</code>.
    </p>
  );
}

/** Props of {@link RouteEntry}. */
interface RouteEntryProps {
  /** The route. */
  route: Route;
  /** The named schemas. */
  schemas: Schemas;
}

/**
 * Shows one route: who may call it, what it takes, what it answers.
 *
 * @param props - The route.
 * @returns The entry.
 */
function RouteEntry({ route, schemas }: RouteEntryProps) {
  const { id, method, path, operation } = route;
  const { parameters, requestBody, responses } = operation;
  const answers = Object.entries(responses);
  const successes = answers.filter(([status]) => status.startsWith('2'));
  const errors = answers.filter(([status]) => !status.startsWith('2'));
  return (
    <article id={id} aria-labelledby={`${id}-title`}>
      <h4 id={`${id}-title`}>{operation.summary}</h4>
      <p className="wt-reference-address">
        <code>
          <b>{method}</b> {path}
        </code>
      </p>
      <Prose text={operation.description} />
      <Access security={operation.security} />
      {parameters.length > 0 ? (
        <>
          <h5>Parameters</h5>
          <dl className="wt-reference-fields">
            {parameters.map((parameter) => (
              <Field
                key={parameter.name}
                name={parameter.name}
                node={parameter.schema}
                description={parameter.description}
                presence={`in the ${parameter.in}, ${parameter.required ? 'required' : 'optional'}`}
                schemas={schemas}
                use="sent"
              />
            ))}
          </dl>
        </>
      ) : null}
      {requestBody ? (
        <>
          <h5>JSON body</h5>
          {objectsIn(requestBody.content['application/json'].schema, schemas).map((body, index) => (
            <Fields key={index} node={body} schemas={schemas} use="sent" />
          ))}
        </>
      ) : null}
      {successes.map(([status, { description, content }]) => (
        <Fragment key={status}>
          <h5>
            Answer <code>{status}</code>
          </h5>
          <Prose text={description} />
          {content
            ? objectsIn(content['application/json'].schema, schemas).map((body, index) => (
                <Fields key={index} node={body} schemas={schemas} use="received" />
              ))
            : null}
        </Fragment>
      ))}
      <h5>Errors</h5>
      <dl className="wt-reference-fields">
        {errors.map(([status, { description }]) => (
          <div key={status}>
            <dt>
              <code>{status}</code>
            </dt>
            <dd>
              <Prose text={description} />
            </dd>
          </div>
        ))}
      </dl>
    </article>
  );
}

/** Props of {@link Contents}. */
interface ContentsProps {
  /** The sections to list. */
  groups: readonly Section[];
}

/**
 * Lists the routes as links. A narrow window folds the list away.
 *
 * @param props - The sections.
 * @returns The navigation.
 */
function Contents({ groups }: ContentsProps) {
  const [wide] = useState(() => !window.matchMedia(ONE_PANE_QUERY).matches);
  return (
    <nav aria-label="API reference">
      <details open={wide}>
        <summary>Contents</summary>
        <ul>
          {groups.map(({ title, routes }) => (
            <li key={title}>
              {title}
              <ul>
                {routes.map(({ id, operation }) => (
                  <li key={id}>
                    <a href={`#${id}`}>{operation.summary}</a>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      </details>
    </nav>
  );
}

/** Props of {@link ReferenceBody}. */
interface ReferenceBodyProps {
  /** The reference. */
  reference: Reference;
}

/**
 * Shows the reference, and moves to the route the address names, which was not
 * on the page yet when the browser looked for it.
 *
 * @param props - The reference.
 * @returns The contents and the routes.
 */
function ReferenceBody({ reference }: ReferenceBodyProps) {
  const { schemas, securitySchemes } = reference.components;
  const groups = sections(reference);
  const error = schemas['ErrorResponse'];
  useEffect(() => {
    document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, []);
  return (
    <div className="wt-reference-body">
      <Contents groups={groups} />
      <div>
        <section>
          <h3>Calling the API</h3>
          <p>
            The API answers at <code>{reference.servers[0].url}</code>. It takes and answers with
            JSON.
          </p>
          <Prose text={securitySchemes.bearer.description} />
          {error ? (
            <>
              <h4>Error body</h4>
              <p>Every error answers with these fields, unless its route says otherwise.</p>
              <Fields node={error} schemas={schemas} use="received" />
            </>
          ) : null}
        </section>
        {groups.map(({ title, routes }) => (
          <section key={title}>
            <h3>{title}</h3>
            {routes.map((route) => (
              <RouteEntry key={route.id} route={route} schemas={schemas} />
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}

/**
 * Shows the API reference to anyone, signed in or not.
 *
 * @returns The page.
 */
export function ApiReferencePage() {
  const [reference, setReference] = useState<Reference | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    loadReference(controller.signal).then(setReference, () => {
      if (!controller.signal.aborted) {
        setFailed(true);
      }
    });
    return () => {
      controller.abort();
    };
  }, [attempt]);

  return (
    <div className="wt-reference">
      <header className="wt-page-head">
        <h2>API reference</h2>
      </header>
      {reference ? (
        <ReferenceBody reference={reference} />
      ) : failed ? (
        <LoadError
          message="The API reference could not be loaded."
          onRetry={() => {
            setFailed(false);
            setAttempt(attempt + 1);
          }}
        />
      ) : (
        <SkeletonRows count={6} label="Loading the API reference" />
      )}
    </div>
  );
}
