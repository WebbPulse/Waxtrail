/**
 * The Waxtrail API as the console uses it.
 */

import {
  readAllPages,
  type ApiClient,
  type PagedResponse,
  type PageFetcher,
} from '@webbpulse/api-client';

import { hasStatus } from './errors';
import {
  ApiKeyPageSchema,
  AuditEventSchema,
  CheckRunPageSchema,
  CheckRunSchema,
  DayProofSchema,
  EventCountSchema,
  EventExportSchema,
  EventPageSchema,
  FacetsSchema,
  IdentityPageSchema,
  MintedKeySchema,
  VerificationSchema,
  type ApiKey,
  type AuditEvent,
  type CheckRun,
  type DayProof,
  type EventCount,
  type EventExport,
  type ExportFormat,
  type Facets,
  type MintedKey,
  type Scope,
  type Verification,
} from './schemas';

/** The most events one list request asks for. */
export const EVENT_PAGE_SIZE = 50;

/** The most recorded checks one list request asks for. */
export const CHECK_PAGE_SIZE = 20;

/** The most keys one list request asks for, which is the most the API gives. */
export const KEY_PAGE_SIZE = 100;

/** The most organizations one identity request asks for, which is the most the API gives. */
export const ORGANIZATION_PAGE_SIZE = 500;

/** Who an API key is, without any part of its secret. */
export interface Identity {
  /** The key's id, which is not a secret. */
  key_id: string;
  /** The label the key was given, or an empty string. */
  name: string;
  /** What the key may do. */
  scopes: readonly string[];
  /** Every organization the key can read. Empty without `events:read`. */
  organizations: readonly string[];
}

/** What narrows an event list. An absent field does not filter. */
export interface EventFilters {
  /** The actor's exact id. */
  actor?: string;
  /** The exact action, such as `issue.created`. */
  action?: string;
  /** The target's exact type. */
  targetType?: string;
  /** The target's exact id. The API takes it only alongside `targetType`. */
  targetId?: string;
  /** The earliest time, as an ISO 8601 instant. */
  from?: string;
  /** The latest time, as an ISO 8601 instant. */
  to?: string;
}

/** What a new key is made from. */
export interface NewKey {
  /** A label to tell the key by. */
  name: string;
  /** What it may do. */
  scopes: readonly Scope[];
  /** When it stops working, as an ISO 8601 instant, or null for never. */
  expiresAt: string | null;
}

/** The requests the console makes. */
export interface WaxtrailApi {
  /** Reads who the key is and every organization it can read. */
  identify: () => Promise<Identity>;
  /** Reads one page of an organization's events, newest first. */
  listEvents: (
    organizationId: string,
    filters: EventFilters,
    cursor?: string,
    signal?: AbortSignal,
  ) => Promise<PagedResponse<AuditEvent>>;
  /** Counts the events that match the filters, or a lower bound when there are very many. */
  countEvents: (
    organizationId: string,
    filters: EventFilters,
    signal?: AbortSignal,
  ) => Promise<EventCount>;
  /** Reads one event by its sequence, or null when the organization has none there. */
  readEvent: (
    organizationId: string,
    seq: number,
    signal?: AbortSignal,
  ) => Promise<AuditEvent | null>;
  /** Reads the actions and target types the organization's events have used. */
  readFacets: (organizationId: string, signal?: AbortSignal) => Promise<Facets>;
  /** Recomputes the hash chain from one sequence to another, one page at a time. */
  verify: (
    organizationId: string,
    range: { fromSeq: number; toSeq?: number },
    signal?: AbortSignal,
  ) => Promise<Verification>;
  /** Reads one page of an organization's recorded checks, newest first. */
  listChecks: (
    organizationId: string,
    page?: { cursor?: string | undefined; limit?: number },
    signal?: AbortSignal,
  ) => Promise<PagedResponse<CheckRun>>;
  /** Starts a recorded check of the whole chain, or continues one by its id, one page at a time. */
  recordCheck: (organizationId: string, runId?: string, signal?: AbortSignal) => Promise<CheckRun>;
  /** Reads the proof that ties the organization to a UTC day's signed root, or null when the day has none. */
  readDayProof: (
    organizationId: string,
    day: string,
    signal?: AbortSignal,
  ) => Promise<DayProof | null>;
  /** Starts exporting the events that match the filters. */
  startExport: (
    organizationId: string,
    filters: EventFilters,
    format: ExportFormat,
  ) => Promise<EventExport>;
  /** Reads how an export stands, with a fresh download link once it is complete. */
  readExport: (exportId: string, signal?: AbortSignal) => Promise<EventExport>;
  /** Reads one page of the tenant's API keys, revoked ones included. */
  listKeys: PageFetcher<ApiKey>;
  /** Creates a key and answers with its secret, once. */
  createKey: (key: NewKey) => Promise<MintedKey>;
  /** Replaces a key. The old one keeps working for the grace period. */
  rotateKey: (keyId: string, graceSeconds: number) => Promise<MintedKey>;
  /** Revokes a key, and every key it created. */
  revokeKey: (keyId: string) => Promise<void>;
}

/**
 * Names the filters as the API does.
 *
 * @param organizationId - The organization whose events are read.
 * @param filters - The filters.
 * @returns The API's fields, undefined where a filter is unset.
 */
function eventSelection(
  organizationId: string,
  filters: EventFilters,
): Record<string, string | undefined> {
  return {
    organization_id: organizationId,
    actor: filters.actor,
    action: filters.action,
    target_type: filters.targetType,
    target_id: filters.targetId,
    from: filters.from,
    to: filters.to,
  };
}

/**
 * Builds the API over a transport.
 *
 * @param client - The transport, already carrying the caller's API key.
 * @returns The API.
 */
export function createWaxtrailApi(client: ApiClient): WaxtrailApi {
  return {
    identify: async () => {
      let key: Omit<Identity, 'organizations'> = { key_id: '', name: '', scopes: [] };
      const organizations = await readAllPages<string>({
        reason: 'completeness-critical',
        fetchPage: async (cursor, { signal }) => {
          const { data } = await client.get('/v1/me', {
            query: { cursor, limit: ORGANIZATION_PAGE_SIZE },
            signal,
            parse: IdentityPageSchema,
          });
          key = { key_id: data.key_id, name: data.name, scopes: data.scopes };
          return { items: data.organizations, nextCursor: data.next_cursor };
        },
      });
      return { ...key, organizations };
    },
    listEvents: async (organizationId, filters, cursor, signal) => {
      const { data } = await client.get('/v1/events', {
        query: {
          ...eventSelection(organizationId, filters),
          cursor,
          limit: EVENT_PAGE_SIZE,
        },
        ...(signal ? { signal } : {}),
        parse: EventPageSchema,
      });
      return {
        items: data.events,
        next_cursor: data.next_cursor ?? null,
        total: null,
        total_is_lower_bound: false,
      };
    },
    countEvents: async (organizationId, filters, signal) => {
      const { data } = await client.get('/v1/events', {
        query: { ...eventSelection(organizationId, filters), include_total: true, limit: 1 },
        ...(signal ? { signal } : {}),
        parse: EventCountSchema,
      });
      return data;
    },
    readEvent: async (organizationId, seq, signal) => {
      try {
        const { data } = await client.get(`/v1/events/${String(seq)}`, {
          query: { organization_id: organizationId },
          ...(signal ? { signal } : {}),
          parse: AuditEventSchema,
        });
        return data;
      } catch (error) {
        if (hasStatus(error, 404)) {
          return null;
        }
        throw error;
      }
    },
    readFacets: async (organizationId, signal) => {
      const { data } = await client.get('/v1/facets', {
        query: { organization_id: organizationId },
        ...(signal ? { signal } : {}),
        parse: FacetsSchema,
      });
      return data;
    },
    verify: async (organizationId, range, signal) => {
      const { data } = await client.get('/v1/verify', {
        query: {
          organization_id: organizationId,
          from_seq: range.fromSeq,
          to_seq: range.toSeq,
        },
        ...(signal ? { signal } : {}),
        parse: VerificationSchema,
      });
      return data;
    },
    listChecks: async (organizationId, { cursor, limit = CHECK_PAGE_SIZE } = {}, signal) => {
      const { data } = await client.get('/v1/verify-runs', {
        query: { organization_id: organizationId, cursor, limit },
        ...(signal ? { signal } : {}),
        parse: CheckRunPageSchema,
      });
      return {
        items: data.runs,
        next_cursor: data.next_cursor ?? null,
        total: null,
        total_is_lower_bound: false,
      };
    },
    recordCheck: async (organizationId, runId, signal) => {
      const { data } = await client.post(
        '/v1/verify-runs',
        { organization_id: organizationId, ...(runId === undefined ? {} : { run_id: runId }) },
        { ...(signal ? { signal } : {}), parse: CheckRunSchema },
      );
      return data;
    },
    readDayProof: async (organizationId, day, signal) => {
      try {
        const { data } = await client.get(
          `/v1/streams/${encodeURIComponent(organizationId)}/proof`,
          { query: { date: day }, ...(signal ? { signal } : {}), parse: DayProofSchema },
        );
        return data;
      } catch (error) {
        if (hasStatus(error, 404)) {
          return null;
        }
        throw error;
      }
    },
    startExport: async (organizationId, filters, format) => {
      const { data } = await client.post(
        '/v1/exports',
        { ...eventSelection(organizationId, filters), format },
        { parse: EventExportSchema },
      );
      return data;
    },
    readExport: async (exportId, signal) => {
      const { data } = await client.get(`/v1/exports/${encodeURIComponent(exportId)}`, {
        ...(signal ? { signal } : {}),
        parse: EventExportSchema,
      });
      return data;
    },
    listKeys: async (cursor, { signal }) => {
      const { data } = await client.get('/v1/api-keys', {
        query: { cursor, limit: KEY_PAGE_SIZE },
        signal,
        parse: ApiKeyPageSchema,
      });
      return { items: data.items, nextCursor: data.next_cursor };
    },
    createKey: async ({ name, scopes, expiresAt }) => {
      const { data } = await client.post(
        '/v1/api-keys',
        { name, scopes, expires_at: expiresAt },
        { parse: MintedKeySchema },
      );
      return data;
    },
    rotateKey: async (keyId, graceSeconds) => {
      const { data } = await client.post(
        `/v1/api-keys/${encodeURIComponent(keyId)}/rotate`,
        { grace_seconds: graceSeconds },
        { parse: MintedKeySchema },
      );
      return data;
    },
    revokeKey: async (keyId) => {
      await client.delete(`/v1/api-keys/${encodeURIComponent(keyId)}`);
    },
  };
}
