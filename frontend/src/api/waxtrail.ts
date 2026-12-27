/**
 * The Waxtrail API as the console uses it.
 */

import type { ApiClient, PagedResponse } from '@webbpulse/api-client';

import { EventPageSchema, VerificationSchema, type AuditEvent, type Verification } from './schemas';

/** The most events one list request asks for. */
export const EVENT_PAGE_SIZE = 50;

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

/** The reads the event screens make. */
export interface WaxtrailApi {
  /** Reads one page of an organization's events, newest first. */
  listEvents: (
    organizationId: string,
    filters: EventFilters,
    cursor?: string,
    signal?: AbortSignal,
  ) => Promise<PagedResponse<AuditEvent>>;
  /** Recomputes the hash chain from one sequence to another, one page at a time. */
  verify: (
    organizationId: string,
    range: { fromSeq: number; toSeq?: number },
    signal?: AbortSignal,
  ) => Promise<Verification>;
}

/**
 * Builds the API over a transport.
 *
 * @param client - The transport, already carrying the caller's API key.
 * @returns The API.
 */
export function createWaxtrailApi(client: ApiClient): WaxtrailApi {
  return {
    listEvents: async (organizationId, filters, cursor, signal) => {
      const { data } = await client.get('/v1/events', {
        query: {
          organization_id: organizationId,
          actor: filters.actor,
          action: filters.action,
          target_type: filters.targetType,
          target_id: filters.targetId,
          from: filters.from,
          to: filters.to,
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
  };
}
