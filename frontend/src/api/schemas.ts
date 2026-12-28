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

/** How many events a set of filters matches. */
export const EventCountSchema = z.object({
  total: z.number().int().nonnegative(),
  total_is_lower_bound: z.boolean(),
});

/** How many events a set of filters matches, exactly or at least. */
export type EventCount = z.infer<typeof EventCountSchema>;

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

/** One recorded check of an organization's whole chain. */
export const CheckRunSchema = z.object({
  run_id: z.string(),
  organization_id: z.string(),
  status: z.enum(['unfinished', 'passed', 'failed']),
  started_at: z.string(),
  updated_at: z.string(),
  key_id: z.string(),
  to_seq: z.number().int(),
  checked: z.number().int(),
  head_seq: z.number().int(),
  checkpoint: VerificationSchema.shape.checkpoint,
  broken_link: VerificationSchema.shape.broken_link,
});

/** One recorded check of an organization's whole chain. */
export type CheckRun = z.infer<typeof CheckRunSchema>;

/** One page of recorded checks, newest first. */
export const CheckRunPageSchema = z.object({
  runs: z.array(CheckRunSchema),
  next_cursor: z.string().nullish(),
});

/** A SHA-256 hash, as the API writes it. */
const HashSchema = z.string().regex(/^[0-9a-f]{64}$/);

/** The path from an organization's chain to a day's Merkle root. */
export const InclusionProofSchema = z.object({
  date: z.string(),
  tree_size: z.number().int().positive(),
  leaf_index: z.number().int().nonnegative(),
  leaf: z.object({
    tenant_id: z.string(),
    organization_id: z.string(),
    seq: z.number().int().positive(),
    hash: HashSchema,
  }),
  path: z.array(HashSchema),
});

/** The path from an organization's chain to a day's Merkle root. */
export type InclusionProof = z.infer<typeof InclusionProofSchema>;

/** An organization's proof for a day, with the signed root it should lead to. */
export const DayProofSchema = z.object({
  organization_id: z.string(),
  proof: InclusionProofSchema,
  statement: z.object({
    date: z.string(),
    tree_size: z.number().int(),
    root_hash: HashSchema,
    computed_at: z.string(),
  }),
});

/** An organization's proof for a day, with the signed root it should lead to. */
export type DayProof = z.infer<typeof DayProofSchema>;

/** What a key may do. */
export const ScopeSchema = z.enum(['events:write', 'events:read', 'org:manage']);

/** What a key may do. */
export type Scope = z.infer<typeof ScopeSchema>;

/** One API key as the API lists it, without its secret. */
export const ApiKeySchema = z.object({
  key_id: z.string(),
  name: z.string(),
  prefix: z.string(),
  scopes: z.array(z.string()),
  created_by: z.string().nullish(),
  created_at: z.string(),
  expires_at: z.string().nullable(),
  last_used_at: z.string(),
  revoked_at: z.string(),
});

/** One API key as the API lists it, without its secret. */
export type ApiKey = z.infer<typeof ApiKeySchema>;

/** One page of API keys. */
export const ApiKeyPageSchema = z.object({
  items: z.array(ApiKeySchema),
  next_cursor: z.string().nullish(),
});

/** Who the calling key is, and one page of the organizations it can read. */
export const IdentityPageSchema = z.object({
  key_id: z.string(),
  name: z.string(),
  scopes: z.array(z.string()),
  organizations: z.array(z.string()),
  next_cursor: z.string().nullish(),
});

/** A key at the one moment the API answers with its secret. */
export const MintedKeySchema = ApiKeySchema.extend({ secret: z.string() });

/** A key at the one moment the API answers with its secret. */
export type MintedKey = z.infer<typeof MintedKeySchema>;

/** The file formats an export can have. */
export const ExportFormatSchema = z.enum(['csv', 'jsonl']);

/** A file format an export can have. */
export type ExportFormat = z.infer<typeof ExportFormatSchema>;

/** Why an export stopped. A reason the console does not know reads as `internal`. */
export const ExportErrorSchema = z
  .enum(['too_large', 'unreadable_event', 'tenant_shredded', 'internal'])
  .catch('internal');

/** Why an export stopped. */
export type ExportError = z.infer<typeof ExportErrorSchema>;

/** One export, with a short-lived HTTPS link to its file once it is complete. */
export const EventExportSchema = z.object({
  export_id: z.string(),
  status: z.enum(['pending', 'complete', 'failed']),
  events: z.number().int().nullish(),
  error: ExportErrorSchema.nullish(),
  download_url: z.url({ protocol: /^https$/ }).nullish(),
});

/** One export, with a short-lived HTTPS link to its file once it is complete. */
export type EventExport = z.infer<typeof EventExportSchema>;

/** The actions and target types an organization's events have used. */
export const FacetsSchema = z.object({
  actions: z.array(z.string()),
  target_types: z.array(z.string()),
  truncated: z.boolean(),
});

/** The actions and target types an organization's events have used. */
export type Facets = z.infer<typeof FacetsSchema>;
