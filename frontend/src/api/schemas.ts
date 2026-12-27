/**
 * The shapes of the Waxtrail API's answers, checked where they enter the console.
 * An event keeps the fields the console does not know, because its hash covers them.
 */

import { z } from 'zod';

/** How an event ended. */
export const OutcomeSchema = z.enum(['succeeded', 'denied', 'failed']);

/** How an event ended. */
export type Outcome = z.infer<typeof OutcomeSchema>;

/** Who did it. */
export const ActorSchema = z.looseObject({
  id: z.string(),
  kind: z.string(),
  name: z.string().optional(),
  source: z.string().optional(),
  ip: z.string().optional(),
  amr: z.array(z.string()).optional(),
  credential: z.looseObject({ id: z.string(), kind: z.string().optional() }).optional(),
  on_behalf_of: z
    .looseObject({ id: z.string(), kind: z.string().optional(), name: z.string().optional() })
    .optional(),
  parent_id: z.string().optional(),
});

/** What it was done to. */
export const TargetSchema = z.looseObject({
  type: z.string(),
  id: z.string(),
  label: z.string().optional(),
  version: z.union([z.string(), z.number()]).optional(),
});

/** One recorded event, with its place in the hash chain. */
export const AuditEventSchema = z.looseObject({
  id: z.string(),
  organization_id: z.string(),
  seq: z.number().int(),
  occurred_at: z.string(),
  received_at: z.string(),
  action: z.string(),
  actor: ActorSchema,
  target: TargetSchema.optional(),
  context: z.record(z.string(), z.unknown()).optional(),
  outcome: OutcomeSchema,
  dry_run: z.boolean().optional(),
  reason: z.string().optional(),
  payload: z.unknown().optional(),
  before: z.unknown().optional(),
  after: z.unknown().optional(),
  prev_hash: z.string(),
  hash: z.string(),
});

/** One recorded event, with its place in the hash chain. */
export type AuditEvent = z.infer<typeof AuditEventSchema>;

/** One page of events, newest first. */
export const EventPageSchema = z.object({
  events: z.array(AuditEventSchema),
  next_cursor: z.string().nullish(),
});

/** What the API found when it recomputed part of an organization's hash chain. */
export const VerificationSchema = z.object({
  ok: z.boolean(),
  organization_id: z.string(),
  head: z.object({ seq: z.number().int(), hash: z.string() }),
  from_seq: z.number().int(),
  to_seq: z.number().int(),
  checked: z.number().int(),
  checkpoint: z
    .object({
      seq: z.number().int(),
      hash: z.string(),
      anchored_at: z.string(),
      matches: z.boolean(),
    })
    .nullish(),
  broken_link: z
    .object({
      seq: z.number().int(),
      reason: z.string(),
      event_id: z.string().nullish(),
      expected_hash: z.string().nullish(),
      actual_hash: z.string().nullish(),
    })
    .nullish(),
  next_from_seq: z.number().int().nullish(),
});

/** What the API found when it recomputed part of an organization's hash chain. */
export type Verification = z.infer<typeof VerificationSchema>;
