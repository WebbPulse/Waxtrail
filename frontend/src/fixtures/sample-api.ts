/**
 * A stand-in for the Waxtrail API that answers with made-up events, for design
 * review and component tests. Only `vite --mode fixtures` and tests load it.
 */

import { z } from 'zod';

import type { Identity } from '../api/waxtrail';
import {
  ApiKeySchema,
  ExportFormatSchema,
  type ApiKey,
  type AuditEvent,
  type CheckRun,
  type DayProof,
  type EventExport,
  type ExportError,
  type Outcome,
  type Verification,
} from '../api/schemas';
import { computeHash, GENESIS_HASH } from '../viewer/hash';
import { leafHash, nodeHash } from '../viewer/merkle';
import { createSampleAccounts, type SampleAccountOptions } from './sample-accounts';

/** The organization the sample events belong to. */
export const SAMPLE_ORGANIZATION = 'org_northwind';

/** Another organization, with only a few events. */
export const OTHER_SAMPLE_ORGANIZATION = 'org_southridge';

/** How many events the other organization has. */
const OTHER_TOTAL = 12;

/** The most events one verification answers for, as in the API. */
const VERIFY_PAGE = 500;

/** The time of the newest sample event. */
const NEWEST = Date.parse('2026-12-27T16:42:09Z');

const ACTORS: readonly AuditEvent['actor'][] = [
  {
    id: 'user_01M9AVA',
    kind: 'user',
    name: 'Ava Lindqvist',
    ip: '203.0.113.24',
    amr: ['pwd', 'otp'],
  },
  { id: 'user_01M9TOM', kind: 'user', name: 'Tomás Rivera', ip: '198.51.100.7', amr: ['pwd'] },
  { id: 'svc_deploy', kind: 'service', name: 'Deploy bot', source: 'github-actions' },
  { id: 'user_01M9KEI', kind: 'user', name: 'Keiko Mori', ip: '203.0.113.80', amr: ['hwk'] },
];

/** One kind of sample event. */
interface Sample {
  action: string;
  target: NonNullable<AuditEvent['target']>;
  outcome?: Outcome;
  reason?: string;
  before?: Record<string, unknown>;
  after?: Record<string, unknown>;
}

const SAMPLES: readonly Sample[] = [
  {
    action: 'issue.updated',
    target: { type: 'issue', id: 'iss_0412', label: 'NW-412' },
    before: { status: 'In review', assignee: 'user_01M9TOM', estimate: 3 },
    after: { status: 'Done', assignee: 'user_01M9AVA', estimate: 3 },
  },
  { action: 'issue.created', target: { type: 'issue', id: 'iss_0419', label: 'NW-419' } },
  {
    action: 'member.role_changed',
    target: { type: 'member', id: 'user_01M9TOM', label: 'Tomás Rivera' },
    before: { role: 'member' },
    after: { role: 'admin' },
  },
  {
    action: 'api_key.created',
    target: { type: 'api_key', id: 'key_7Q2', label: 'CI ingest' },
    after: { scopes: ['events:write'] },
  },
  {
    action: 'workspace.export',
    target: { type: 'workspace', id: 'ws_northwind', label: 'Northwind' },
    outcome: 'denied',
    reason: 'Exports need the owner role.',
  },
  { action: 'release.deployed', target: { type: 'release', id: 'rel_188', label: '2026-12-27' } },
  { action: 'session.started', target: { type: 'session', id: 'ses_9F1' } },
  {
    action: 'integration.sync',
    target: { type: 'integration', id: 'int_github', label: 'GitHub' },
    outcome: 'failed',
    reason: 'The remote server closed the connection.',
  },
  {
    action: 'document.published',
    target: { type: 'document', id: 'doc_31', label: 'On-call guide' },
  },
];

/**
 * Makes a stable 64-digit hexadecimal string from a number. It is a stand-in,
 * not a real digest.
 *
 * @param seed - The number.
 * @returns The digits.
 */
function sampleHash(seed: number): string {
  let state = (seed * 2654435761) >>> 0;
  let digits = '';
  while (digits.length < 64) {
    state = (Math.imul(state ^ (state >>> 15), 2246822519) + 3266489917) >>> 0;
    digits += state.toString(16).padStart(8, '0');
  }
  return digits;
}

/** A sample event before it is linked. */
type SampleRecord = Pick<
  AuditEvent,
  | 'id'
  | 'organization_id'
  | 'seq'
  | 'occurred_at'
  | 'received_at'
  | 'action'
  | 'actor'
  | 'target'
  | 'context'
  | 'before'
  | 'after'
  | 'outcome'
  | 'dry_run'
  | 'reason'
>;

/**
 * Builds the sample event at a sequence, before it is linked.
 *
 * @param seq - The sequence, from 1.
 * @param total - The sequence of the newest event.
 * @returns The event.
 */
function sampleRecord(seq: number, total: number): SampleRecord {
  const age = total - seq;
  const at = new Date(NEWEST - age * 17 * 60_000 - (age % 7) * 43_000);
  const sample = SAMPLES[(age * 5) % SAMPLES.length] ?? SAMPLES[0]!;
  const actor = ACTORS[(age * 3 + (age % 5)) % ACTORS.length] ?? ACTORS[0]!;
  return {
    outcome: 'succeeded',
    ...sample,
    id: `01MAX${String(seq).padStart(21, '0')}`,
    organization_id: SAMPLE_ORGANIZATION,
    seq,
    occurred_at: at.toISOString(),
    received_at: new Date(at.getTime() + 180).toISOString(),
    actor,
    context: {
      environment: 'production',
      request_id: `req_${sampleHash(seq).slice(0, 12)}`,
      correlation_id: `cor_${sampleHash(seq + 9000).slice(0, 12)}`,
    },
    dry_run: false,
  };
}

/**
 * Links the sample events into one chain, oldest first.
 *
 * @param organization - The organization they belong to.
 * @param total - How many events there are.
 * @param tamperedAt - The sequence whose record is altered after it was hashed.
 * @returns The events, newest first.
 */
async function sampleChain(
  organization: string,
  total: number,
  tamperedAt?: number,
): Promise<AuditEvent[]> {
  const events: AuditEvent[] = [];
  let previous = GENESIS_HASH;
  for (let seq = 1; seq <= total; seq += 1) {
    const record = {
      ...sampleRecord(seq, total),
      organization_id: organization,
      prev_hash: previous,
    };
    previous = await computeHash(record);
    events.push({
      ...record,
      hash: previous,
      ...(seq === tamperedAt ? { action: 'issue.tampered' } : {}),
    });
  }
  return events.reverse();
}

/** What a sample API holds. */
export interface SampleApiOptions {
  /** How many events the organization has recorded. Defaults to 1284. */
  total?: number;
  /** The sequence whose stored event no longer matches its hash. */
  brokenAt?: number;
  /** The key the API accepts. Any key works when absent. */
  apiKey?: string;
  /** The keys the tenant has. Defaults to a few made-up ones. */
  keys?: readonly ApiKey[];
  /** Why every export fails. They succeed when absent. */
  exportError?: ExportError;
  /** The recorded checks of every organization, newest first. None when absent. */
  checks?: readonly CheckRun[];
  /** What the key says it is, where that differs from the sample admin key. */
  identity?: Partial<Identity>;
  /** The accounts people sign in with. Signed out when absent. */
  account?: SampleAccountOptions;
}

/** What the sample API reads of a new key. */
const NewKeySchema = ApiKeySchema.pick({ name: true, scopes: true, expires_at: true });

/** What the sample API reads of an export request: a format and the event filters. */
const NewExportSchema = z.object({ format: ExportFormatSchema }).catchall(z.string());

/** What the sample API reads of a request for a recorded check. */
const NewCheckSchema = z.object({ organization_id: z.string(), run_id: z.string().optional() });

/** A sample export and what it will finish as. */
interface SampleExport {
  /** What the API answers once it has finished. */
  finished: EventExport;
  /** How often it has been read. */
  reads: number;
}

/**
 * Builds past checks of a sample organization, one a day.
 *
 * @param count - How many there are.
 * @param newest - What sets the newest one apart.
 * @returns The checks, newest first.
 */
export function sampleChecks(count: number, newest: Partial<CheckRun> = {}): CheckRun[] {
  return Array.from({ length: count }, (_, age) => {
    const started = NEWEST - 7_200_000 - age * 86_400_000;
    const covered = Math.max(1200 - age * 20, 1);
    return {
      run_id: `01MAX${String(count - age).padStart(21, '0')}`,
      organization_id: SAMPLE_ORGANIZATION,
      status: 'passed',
      started_at: new Date(started).toISOString(),
      updated_at: new Date(started + 4000).toISOString(),
      key_id: 'key_auditor',
      to_seq: covered,
      checked: covered,
      head_seq: covered,
      ...(age === 0 ? newest : {}),
    };
  });
}

/** The start of the sample key that a person is signed in with. */
export const SAMPLE_KEY_PREFIX = 'wax_sample01';

/** The sample keys. */
export const SAMPLE_KEYS: readonly ApiKey[] = [
  {
    key_id: 'key_console',
    name: 'Console admin',
    prefix: SAMPLE_KEY_PREFIX,
    scopes: ['events:read', 'events:write', 'org:manage'],
    created_by: 'user:01MAVSAMPLEPERSON000000001',
    created_at: '2026-10-02T09:12:00Z',
    expires_at: null,
    last_used_at: '2026-12-27T16:40:00Z',
    revoked_at: '',
  },
  {
    key_id: 'key_ingest',
    name: 'Production ingest',
    prefix: 'wax_9fQ2mTz7',
    scopes: ['events:write'],
    created_by: 'key_console',
    created_at: '2026-10-02T09:15:00Z',
    expires_at: null,
    last_used_at: '2026-12-27T16:42:00Z',
    revoked_at: '',
  },
  {
    key_id: 'key_auditor',
    name: 'Year-end auditor',
    prefix: 'wax_Lk83hWpa',
    scopes: ['events:read'],
    created_by: 'key_console',
    created_at: '2026-12-01T14:00:00Z',
    expires_at: '2099-01-31T00:00:00Z',
    last_used_at: '',
    revoked_at: '',
  },
  {
    key_id: 'key_old',
    name: 'Old ingest',
    prefix: 'wax_c0Yx51Ra',
    scopes: ['events:write'],
    created_by: null,
    created_at: '2026-08-11T10:00:00Z',
    expires_at: null,
    last_used_at: '2026-10-02T09:20:00Z',
    revoked_at: '2026-10-02T09:30:00Z',
  },
];

/**
 * Builds a JSON response.
 *
 * @param body - The body.
 * @param status - The status code.
 * @returns The response.
 */
function json(body: unknown, status = 200): Response {
  return Response.json(body, { status });
}

/**
 * Builds a `fetch` that answers the console's reads with sample events.
 *
 * @param options - What the API holds.
 * @returns The transport.
 */
export function createSampleFetch({
  total = 1284,
  brokenAt,
  apiKey,
  keys = SAMPLE_KEYS,
  exportError,
  checks = [],
  identity,
  account = {},
}: SampleApiOptions = {}): typeof globalThis.fetch {
  const recorded = checks.map((run) => ({ ...run }));
  const accounts = createSampleAccounts(account);
  const chains = new Map([
    [SAMPLE_ORGANIZATION, sampleChain(SAMPLE_ORGANIZATION, total, brokenAt)],
    [OTHER_SAMPLE_ORGANIZATION, sampleChain(OTHER_SAMPLE_ORGANIZATION, OTHER_TOTAL)],
  ]);
  let stored = [...keys];
  const exports = new Map<string, SampleExport>();

  /**
   * Stores a new sample key and answers with its made-up secret.
   *
   * @param key - What the key is made from.
   * @returns The key and its secret.
   */
  function mint(key: Pick<ApiKey, 'name' | 'scopes' | 'expires_at'>): Response {
    const serial = String(stored.length).padStart(3, '0');
    const minted: ApiKey = {
      ...key,
      key_id: `key_new${serial}`,
      prefix: `wax_newkey${serial.slice(-2)}`,
      created_by: 'key_console',
      created_at: new Date().toISOString(),
      last_used_at: '',
      revoked_at: '',
    };
    stored = [...stored, minted];
    return json({ ...minted, secret: `${minted.prefix}_made_up_secret` }, 201);
  }

  /**
   * Answers a request about the tenant's keys.
   *
   * @param request - The request.
   * @param keyId - The key the path names, if any.
   * @returns The answer.
   */
  async function manageKeys(request: Request, keyId: string | undefined): Promise<Response> {
    if (keyId === undefined) {
      return request.method === 'POST'
        ? mint(NewKeySchema.parse(await request.json()))
        : json({ items: stored, next_cursor: null });
    }
    const key = stored.find((candidate) => candidate.key_id === keyId && !candidate.revoked_at);
    if (!key) {
      return json({ detail: { message: 'API key not found.', error_code: 'NOT_FOUND' } }, 404);
    }
    stored = stored.map((candidate) =>
      candidate === key ? { ...key, revoked_at: new Date().toISOString() } : candidate,
    );
    return request.method === 'DELETE' ? new Response(null, { status: 204 }) : mint(key);
  }

  /**
   * Picks the events that match a request's filters.
   *
   * @param events - The events, newest first.
   * @param query - The filters, as search parameters.
   * @returns The matching events, newest first.
   */
  function matching(events: readonly AuditEvent[], query: URLSearchParams): AuditEvent[] {
    const from = query.get('from');
    const to = query.get('to');
    return events.filter(
      (event) =>
        [null, event.actor.id].includes(query.get('actor')) &&
        [null, event.action].includes(query.get('action')) &&
        [null, event.target?.type].includes(query.get('target_type')) &&
        [null, event.target?.id].includes(query.get('target_id')) &&
        (from === null || event.occurred_at >= from) &&
        (to === null || event.occurred_at < to),
    );
  }

  /**
   * Starts a sample export, whose file does not exist.
   *
   * @param request - The request.
   * @returns The pending export.
   */
  async function startExport(request: Request): Promise<Response> {
    const { format, ...filters } = NewExportSchema.parse(await request.json());
    const query = new URLSearchParams(filters);
    const events = matching(await (chains.get(query.get('organization_id') ?? '') ?? []), query);
    const id = `01MAY${String(exports.size + 1).padStart(21, '0')}`;
    exports.set(id, {
      reads: 0,
      finished: {
        export_id: id,
        ...(exportError
          ? { status: 'failed', error: exportError }
          : {
              status: 'complete',
              events: events.length,
              download_url: `https://exports.invalid/${id}.${format}`,
            }),
      },
    });
    return json({ export_id: id, status: 'pending' }, 202);
  }

  /**
   * Answers how a sample export stands: pending when first read, then finished.
   *
   * @param id - The export.
   * @returns The export, or a 404.
   */
  function readExport(id: string): Response {
    const job = exports.get(id);
    if (!job) {
      return json(
        { detail: 'No such export. Exports are deleted a day after they are made.' },
        404,
      );
    }
    job.reads += 1;
    return json(job.reads > 1 ? job.finished : { export_id: id, status: 'pending' });
  }

  /**
   * Answers one page of the event list.
   *
   * @param events - The events, newest first.
   * @param query - The request's search parameters.
   * @returns The page.
   */
  function list(events: readonly AuditEvent[], query: URLSearchParams): Response {
    const found = matching(events, query);
    const start = Number(query.get('cursor') ?? 0);
    const end = start + Number(query.get('limit') ?? 50);
    return json({
      events: found.slice(start, end),
      next_cursor: end < found.length ? String(end) : null,
      ...(query.get('include_total') === 'true'
        ? { total: found.length, total_is_lower_bound: false }
        : {}),
    });
  }

  /**
   * Answers one event by its sequence.
   *
   * @param events - The events, newest first.
   * @param seq - The sequence.
   * @returns The event, or a 404.
   */
  function read(events: readonly AuditEvent[], seq: number): Response {
    const event = events.find((candidate) => candidate.seq === seq);
    return event ? json(event) : json({ detail: 'Event not found.' }, 404);
  }

  /**
   * Answers a check of part of the chain.
   *
   * @param events - The events, newest first.
   * @param query - The request's search parameters.
   * @returns What the check found.
   */
  function verify(events: readonly AuditEvent[], query: URLSearchParams): Response {
    const organization = query.get('organization_id') ?? '';
    const head = events.length;
    const from = Number(query.get('from_seq') ?? 1);
    const last = Math.min(Number(query.get('to_seq') ?? head), head);
    const end = Math.min(last, from + VERIFY_PAGE - 1);
    const broken = brokenAt !== undefined && brokenAt >= from && brokenAt <= end;
    const hashAt = (seq: number): string => events[head - seq]?.hash ?? GENESIS_HASH;
    const anchored = Math.floor(head / 100) * 100;
    const body: Verification = {
      ok: !broken,
      organization_id: organization,
      head: { seq: head, hash: hashAt(head) },
      from_seq: from,
      to_seq: broken ? brokenAt : end,
      checked: Math.max((broken ? brokenAt : end) - from + 1, 0),
      ...(broken
        ? {
            broken_link: {
              seq: brokenAt,
              reason: 'the stored event does not match its hash',
              expected_hash: sampleHash(brokenAt + 5000),
              actual_hash: hashAt(brokenAt),
            },
          }
        : {}),
      ...(!broken && anchored >= from && anchored <= end
        ? {
            checkpoint: {
              seq: anchored,
              hash: hashAt(anchored),
              anchored_at: new Date(NEWEST - 3_600_000).toISOString(),
              matches: true,
            },
          }
        : {}),
      ...(!broken && end < last ? { next_from_seq: end + 1 } : {}),
    };
    return json(body);
  }

  /**
   * Proves an organization is in a past day's root, in a made-up tree of two leaves.
   *
   * @param events - The organization's events, newest first.
   * @param organization - The organization.
   * @param day - The UTC day.
   * @returns The proof, or a 404 when the day has no root that covers the organization.
   */
  async function prove(
    events: readonly AuditEvent[],
    organization: string,
    day: string,
  ): Promise<Response> {
    const anchored = events.find((event) => event.received_at.slice(0, 10) <= day);
    if (!anchored || day >= new Date(NEWEST).toISOString().slice(0, 10)) {
      return json({ detail: 'No signed root for that day covers this stream.' }, 404);
    }
    const leaf = {
      tenant_id: 'tenant_sample',
      organization_id: organization,
      seq: anchored.seq,
      hash: anchored.hash,
    };
    const neighbour = sampleHash(77);
    const body: DayProof = {
      organization_id: organization,
      proof: { date: day, tree_size: 2, leaf_index: 1, leaf, path: [neighbour] },
      statement: {
        date: day,
        tree_size: 2,
        root_hash: await nodeHash(neighbour, await leafHash(leaf)),
        computed_at: new Date(Date.parse(day) + 88_200_000).toISOString(),
      },
    };
    return json(body);
  }

  /**
   * Lists the recorded checks of an organization, newest first.
   *
   * @param query - The request's search parameters.
   * @returns The page.
   */
  function listChecks(query: URLSearchParams): Response {
    const cursor = query.get('cursor');
    const limit = Number(query.get('limit') ?? 50);
    const known = recorded.filter(
      ({ organization_id: owner, run_id: runId }) =>
        owner === query.get('organization_id') && (cursor === null || runId < cursor),
    );
    const runs = known.slice(0, limit);
    return json({
      runs,
      ...(known.length > limit ? { next_cursor: runs.at(-1)?.run_id } : {}),
    });
  }

  /**
   * Verifies the next page of a recorded check, starting one when none is named.
   *
   * @param request - The request.
   * @returns Where the check stands.
   */
  async function recordCheck(request: Request): Promise<Response> {
    const { organization_id: organization, run_id: runId } = NewCheckSchema.parse(
      await request.json(),
    );
    const head = (await (chains.get(organization) ?? Promise.resolve([]))).length;
    const now = new Date().toISOString();
    let run = recorded.find((known) => known.run_id === runId);
    if (!run) {
      run = {
        run_id: `01MB${String(recorded.length + 1).padStart(22, '0')}`,
        organization_id: organization,
        status: 'unfinished',
        started_at: now,
        updated_at: now,
        key_id: 'key_console',
        to_seq: 0,
        checked: 0,
        head_seq: head,
      };
      recorded.unshift(run);
    }
    const end = Math.min(run.to_seq + VERIFY_PAGE, head);
    const broken = brokenAt !== undefined && brokenAt > run.to_seq && brokenAt <= end;
    Object.assign(run, {
      updated_at: now,
      to_seq: broken ? brokenAt - 1 : end,
      checked: broken ? brokenAt : end,
      status: broken ? 'failed' : end === head ? 'passed' : 'unfinished',
      ...(broken
        ? {
            broken_link: { seq: brokenAt, reason: 'the stored event does not match its hash' },
          }
        : {}),
    } satisfies Partial<CheckRun>);
    return json(run);
  }

  /**
   * Answers who the key is, one organization to a page.
   *
   * @param query - The request's search parameters.
   * @returns The key and a page of its organizations.
   */
  function identify(query: URLSearchParams): Response {
    const known = {
      name: 'Console admin',
      scopes: ['events:read', 'events:write', 'org:manage'],
      organizations: total > 0 ? [SAMPLE_ORGANIZATION] : [],
      ...identity,
    };
    const at = Number(query.get('cursor') ?? 0);
    return json({
      ...known,
      key_id: 'key_console',
      organizations: known.organizations.slice(at, at + 1),
      ...(at + 1 < known.organizations.length ? { next_cursor: String(at + 1) } : {}),
    });
  }

  /**
   * Answers the actions and target types a chain has used.
   *
   * @param chain - The organization's events.
   * @returns Both lists, each in order.
   */
  function facets(chain: readonly AuditEvent[]): Response {
    const targetTypes = chain.flatMap(({ target }) => (target ? [target.type] : []));
    return json({
      actions: [...new Set(chain.map(({ action }) => action))].sort(),
      target_types: [...new Set(targetTypes)].sort(),
      truncated: false,
    });
  }

  return async (input, init) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    const chain = chains.get(url.searchParams.get('organization_id') ?? '') ?? [];
    if (url.pathname.startsWith('/v1/identity/')) {
      return accounts.answer(request);
    }
    const bearer = request.headers.get('authorization');
    if (accounts.isToken(bearer)) {
      if (url.pathname === '/v1/me') {
        return accounts.identify(total > 0 ? [...chains.keys()] : []);
      }
    } else if (apiKey !== undefined && bearer !== `Bearer ${apiKey}`) {
      return json({ detail: 'Invalid API key.' }, 401);
    }
    if (url.pathname === '/v1/me') {
      return identify(url.searchParams);
    }
    if (url.pathname === '/v1/events') {
      return list(await chain, url.searchParams);
    }
    const [, seq] = /^\/v1\/events\/(\d+)$/.exec(url.pathname) ?? [];
    if (seq !== undefined) {
      return read(await chain, Number(seq));
    }
    const [, proved] = /^\/v1\/streams\/([^/]+)\/proof$/.exec(url.pathname) ?? [];
    if (proved !== undefined) {
      const organization = decodeURIComponent(proved);
      const events = (await chains.get(organization)) ?? [];
      return prove(events, organization, url.searchParams.get('date') ?? '');
    }
    if (url.pathname === '/v1/facets') {
      return facets(await chain);
    }
    if (url.pathname === '/v1/verify') {
      return verify(await chain, url.searchParams);
    }
    if (url.pathname === '/v1/verify-runs') {
      return request.method === 'POST' ? recordCheck(request) : listChecks(url.searchParams);
    }
    if (url.pathname === '/v1/exports') {
      return startExport(request);
    }
    const [, exportId] = /^\/v1\/exports\/([^/]+)$/.exec(url.pathname) ?? [];
    if (exportId !== undefined) {
      return readExport(exportId);
    }
    const [, keyId] = /^\/v1\/api-keys(?:\/([^/]+))?/.exec(url.pathname) ?? [];
    if (url.pathname.startsWith('/v1/api-keys')) {
      return manageKeys(request, keyId);
    }
    return json({ detail: 'Not found.' }, 404);
  };
}

/** The transport the fixtures mode runs on. */
export const sampleFetch = createSampleFetch({
  checks: sampleChecks(45),
  identity: { organizations: [SAMPLE_ORGANIZATION, OTHER_SAMPLE_ORGANIZATION] },
});
