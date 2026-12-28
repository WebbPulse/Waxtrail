/**
 * The published API reference, `/openapi.json`: its shape, and what its
 * schemas mean in words.
 */

import { z } from 'zod';

/** One schema of the reference, with only the keywords the generator writes. */
const SchemaNodeSchema = z.object({
  $ref: z.string().optional(),
  type: z.string().optional(),
  format: z.string().optional(),
  description: z.string().optional(),
  enum: z.array(z.string()).optional(),
  const: z.string().optional(),
  default: z.unknown().optional(),
  pattern: z.string().optional(),
  minimum: z.number().optional(),
  maximum: z.number().optional(),
  minLength: z.number().optional(),
  maxLength: z.number().optional(),
  minItems: z.number().optional(),
  maxItems: z.number().optional(),
  minProperties: z.number().optional(),
  maxProperties: z.number().optional(),
  required: z.array(z.string()).optional(),
  get properties() {
    return z.record(z.string(), SchemaNodeSchema).optional();
  },
  get items() {
    return SchemaNodeSchema.optional();
  },
  get anyOf() {
    return z.array(SchemaNodeSchema).optional();
  },
});

/** One schema of the reference. */
export type SchemaNode = z.infer<typeof SchemaNodeSchema>;

const ContentSchema = z.object({ 'application/json': z.object({ schema: SchemaNodeSchema }) });

const ParameterSchema = z.object({
  name: z.string(),
  in: z.enum(['path', 'query', 'header']),
  required: z.boolean().optional(),
  description: z.string(),
  schema: SchemaNodeSchema,
});

const OperationSchema = z.object({
  tags: z.tuple([z.string()]),
  summary: z.string(),
  description: z.string(),
  security: z.array(z.object({ bearer: z.array(z.string()) })),
  parameters: z.array(ParameterSchema),
  requestBody: z.object({ content: ContentSchema }).optional(),
  responses: z.record(
    z.string(),
    z.object({ description: z.string(), content: ContentSchema.optional() }),
  ),
});

/** One route of the API. */
export type Operation = z.infer<typeof OperationSchema>;

/** The whole reference. */
export const ReferenceSchema = z.object({
  servers: z.tuple([z.object({ url: z.string() })]),
  paths: z.record(z.string(), z.record(z.string(), OperationSchema)),
  components: z.object({
    schemas: z.record(z.string(), SchemaNodeSchema),
    securitySchemes: z.object({ bearer: z.object({ description: z.string() }) }),
  }),
});

/** The whole reference. */
export type Reference = z.infer<typeof ReferenceSchema>;

/** The reference's named schemas. */
export type Schemas = Reference['components']['schemas'];

/** A route with its address. */
export interface Route {
  /** The heading's anchor. */
  id: string;
  /** The method, in capitals. */
  method: string;
  /** The path, with its parameters in braces. */
  path: string;
  /** What the route does and takes. */
  operation: Operation;
}

/** Routes that belong together. */
export interface Section {
  /** The heading. */
  title: string;
  /** The routes, in the reference's order. */
  routes: Route[];
}

/** What a named schema's reference starts with. */
const REF_PREFIX = '#/components/schemas/';

/** Words for the formats a reader may not know by name. */
const FORMATS: Readonly<Record<string, string>> = {
  'date-time': 'date and time',
  date: 'date',
  ipvanyaddress: 'IP address',
};

/**
 * Reads the reference the site was published with.
 *
 * @param signal - Stops the request.
 * @returns The reference.
 * @throws When it cannot be read, or is something else, such as the site's own page.
 */
export async function loadReference(signal: AbortSignal): Promise<Reference> {
  const response = await fetch('/openapi.json', { signal });
  if (!response.ok) {
    throw new Error(`The API reference answered ${String(response.status)}.`);
  }
  return ReferenceSchema.parse(await response.json());
}

/**
 * Groups the routes under their headings.
 *
 * @param reference - The reference.
 * @returns The sections, in the reference's order.
 */
export function sections(reference: Reference): Section[] {
  const byTitle = new Map<string, Route[]>();
  for (const [path, methods] of Object.entries(reference.paths)) {
    for (const [method, operation] of Object.entries(methods)) {
      const [title] = operation.tags;
      const id = `${method}${path.replaceAll(/[^a-z0-9]+/g, '-')}`.replace(/-$/, '');
      const routes = byTitle.get(title) ?? [];
      routes.push({ id, method: method.toUpperCase(), path, operation });
      byTitle.set(title, routes);
    }
  }
  return [...byTitle].map(([title, routes]) => ({ title, routes }));
}

/**
 * Follows references and lists what a value can be, leaving out null.
 *
 * @param node - The schema.
 * @param schemas - The named schemas.
 * @returns The alternatives; usually one.
 */
export function alternatives(node: SchemaNode, schemas: Schemas): SchemaNode[] {
  if (node.$ref !== undefined) {
    const named = schemas[node.$ref.slice(REF_PREFIX.length)];
    return named ? alternatives(named, schemas) : [];
  }
  if (node.anyOf) {
    return node.anyOf.flatMap((choice) => alternatives(choice, schemas));
  }
  return node.type === 'null' ? [] : [node];
}

/**
 * Tells whether a value may be null.
 *
 * @param node - The schema.
 * @returns True when it may.
 */
function isNullable(node: SchemaNode): boolean {
  return node.anyOf?.some((choice) => choice.type === 'null') ?? false;
}

/**
 * Finds the objects a value holds, itself or as the items of a list.
 *
 * @param node - The schema.
 * @param schemas - The named schemas.
 * @returns The objects that have named fields.
 */
export function objectsIn(node: SchemaNode, schemas: Schemas): SchemaNode[] {
  return alternatives(node, schemas).flatMap((choice) => {
    if (choice.items) {
      return objectsIn(choice.items, schemas);
    }
    return choice.properties ? [choice] : [];
  });
}

/**
 * Names one alternative's type.
 *
 * @param node - The schema, with its references followed.
 * @param schemas - The named schemas.
 * @returns The name.
 */
function alternativeType(node: SchemaNode, schemas: Schemas): string {
  if (node.type === 'array') {
    const item = node.items ? typeName(node.items, schemas) : 'any JSON value';
    return `array of ${item.includes(' ') ? item : `${item}s`}`;
  }
  return FORMATS[node.format ?? ''] ?? node.type ?? 'any JSON value';
}

/**
 * Names a value's type in words.
 *
 * @param node - The schema.
 * @param schemas - The named schemas.
 * @returns The name, such as `string or null`.
 */
export function typeName(node: SchemaNode, schemas: Schemas): string {
  const names = alternatives(node, schemas).map((choice) => alternativeType(choice, schemas));
  return [...new Set(names), ...(isNullable(node) ? ['null'] : [])].join(' or ');
}

/**
 * Says how many of something are allowed.
 *
 * @param least - The fewest, if there is one.
 * @param most - The most, if there is one.
 * @param unit - What is counted, or nothing for a plain number.
 * @returns The sentence part, or null without a limit.
 */
function range(least: number | undefined, most: number | undefined, unit: string): string | null {
  const suffix = unit === '' ? '' : ` ${unit}`;
  if (least !== undefined && most !== undefined) {
    return `${String(least)} to ${String(most)}${suffix}`;
  }
  if (most !== undefined) {
    return `Up to ${String(most)}${suffix}`;
  }
  return least === undefined ? null : `${String(least)} or more${suffix}`;
}

/**
 * Tells whether a greatest number is only the greatest JSON carries exactly.
 *
 * @param most - The greatest number allowed.
 * @returns True when it says nothing about the API.
 */
function isAnyInteger(most: number | undefined): boolean {
  return most === Number.MAX_SAFE_INTEGER;
}

/** What a value is limited to. */
export interface Limits {
  /** Sizes, in words. */
  sizes: string[];
  /** The only values allowed; empty when others are. */
  values: string[];
  /** The regular expression text must match. */
  pattern: string | null;
  /** The value used when none is sent, as JSON. */
  fallback: string | null;
}

/**
 * Lists a value's limits, including those of a list's items.
 *
 * @param node - The schema.
 * @param schemas - The named schemas.
 * @returns The limits.
 */
export function limits(node: SchemaNode, schemas: Schemas): Limits {
  const choices = alternatives(node, schemas);
  const items = choices.flatMap((choice) =>
    choice.items ? alternatives(choice.items, schemas) : [],
  );
  const every = [...choices, ...items];
  const sizes = [
    ...choices.flatMap((choice) => [
      range(choice.minimum, isAnyInteger(choice.maximum) ? undefined : choice.maximum, ''),
      range(choice.minLength, choice.maxLength, 'characters'),
      range(choice.minItems, choice.maxItems, 'items'),
      range(choice.minProperties, choice.maxProperties, 'entries'),
    ]),
    ...items.map((item) => range(item.minLength, item.maxLength, 'characters each')),
  ].filter((size) => size !== null);
  const isEmpty = node.default === undefined || node.default === null;
  return {
    sizes,
    values: every.flatMap((choice) => choice.enum ?? (choice.const ? [choice.const] : [])),
    pattern: every.find((choice) => choice.pattern !== undefined)?.pattern ?? null,
    fallback: isEmpty ? null : JSON.stringify(node.default),
  };
}
