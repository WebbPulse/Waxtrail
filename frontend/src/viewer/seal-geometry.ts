/**
 * The shapes of a wax seal, worked out from a hash so every event presses a
 * different one. Seals are drawn around the origin, about 100 units in radius.
 */

/** A point on the seal. */
type Point = readonly [x: number, y: number];

const OUTLINE_POINTS = 36;
const RIM_NOTCHES = 32;
const RIM_RADIUS = 64;

/**
 * Writes a coordinate with two decimals at most.
 *
 * @param value - The coordinate.
 * @returns The text.
 */
function coordinate(value: number): string {
  return String(Number(value.toFixed(2)));
}

/**
 * Writes a point for an SVG path.
 *
 * @param point - The point.
 * @returns The text.
 */
function at([x, y]: Point): string {
  return `${coordinate(x)} ${coordinate(y)}`;
}

/**
 * Finds a point on a circle around the origin.
 *
 * @param radius - The circle's radius.
 * @param angle - The angle in radians.
 * @returns The point.
 */
function polar(radius: number, angle: number): Point {
  return [radius * Math.cos(angle), radius * Math.sin(angle)];
}

/**
 * Reads an entry of a list that wraps around at both ends.
 *
 * @param list - The list, not empty.
 * @param index - The index, below zero or past the end too.
 * @returns The entry.
 */
function wrapped<T>(list: readonly T[], index: number): T {
  return list[(index + list.length) % list.length]!;
}

/**
 * Joins points into a smooth closed curve.
 *
 * @param points - The points in order.
 * @returns The path data.
 */
function closedCurve(points: readonly Point[]): string {
  const curves = points.map((point, index) => {
    const before = wrapped(points, index - 1);
    const next = wrapped(points, index + 1);
    const after = wrapped(points, index + 2);
    const leave: Point = [
      point[0] + (next[0] - before[0]) / 6,
      point[1] + (next[1] - before[1]) / 6,
    ];
    const arrive: Point = [
      next[0] - (after[0] - point[0]) / 6,
      next[1] - (after[1] - point[1]) / 6,
    ];
    return `C${at(leave)} ${at(arrive)} ${at(next)}`;
  });
  return `M${at(wrapped(points, 0))}${curves.join('')}Z`;
}

/** How a seal's edge is drawn. */
export interface OutlineOptions {
  /** The usual distance from the centre to the edge. */
  base?: number;
  /** How far the edge wanders. */
  wander?: number;
}

/**
 * Draws the uneven edge of the wax from a hash's bytes, with three drips.
 *
 * @param hash - The hash, 64 hexadecimal digits.
 * @param options - How far out the edge is and how much it wanders.
 * @returns The path data.
 */
export function sealOutline(hash: string, { base = 89, wander = 7 }: OutlineOptions = {}): string {
  const bytes = Array.from({ length: 32 }, (_, index) =>
    Number.parseInt(hash.slice(index * 2, index * 2 + 2), 16),
  );
  const raw = Array.from(
    { length: OUTLINE_POINTS },
    (_, index) => (wrapped(bytes, index) / 255 - 0.5) * wander,
  );
  const drips = bytes.slice(29).map((byte) => byte % OUTLINE_POINTS);
  const points = raw.map((offset, index) => {
    const smooth = (wrapped(raw, index - 1) + 2 * offset + wrapped(raw, index + 1)) / 4;
    const dripping = drips.reduce((total, drip, order) => {
      const apart = Math.abs(index - drip);
      const distance = Math.min(apart, OUTLINE_POINTS - apart);
      return total + (order === 0 ? 7 : 4) * Math.exp(-(distance ** 2) / 3);
    }, 0);
    const radius = Math.min(99, Math.max(80, base + smooth + dripping));
    return polar(radius, (index / OUTLINE_POINTS) * Math.PI * 2);
  });
  return closedCurve(points);
}

/**
 * Draws the 32 notches on the rim. Each is as long as one of the hash's first
 * 32 digits is large.
 *
 * @param hash - The hash, 64 hexadecimal digits.
 * @returns The path data.
 */
export function rimNotches(hash: string): string {
  return Array.from({ length: RIM_NOTCHES }, (_, index) => {
    const digit = Number.parseInt(hash.charAt(index), 16);
    const angle = (index / RIM_NOTCHES) * Math.PI * 2 - Math.PI / 2;
    const inner = RIM_RADIUS - 3 - digit * 1.05;
    return `M${at(polar(RIM_RADIUS, angle))}L${at(polar(inner, angle))}`;
  }).join('');
}

/**
 * Draws the scalloped edge of the small seal sign, in a 20 by 20 box.
 *
 * @returns The path data.
 */
export function scallopedEdge(): string {
  const lobes = 10;
  const corner = (index: number): Point => {
    const [x, y] = polar(7.6, (index / lobes) * Math.PI * 2 - Math.PI / 2);
    return [x + 10, y + 10];
  };
  const curves = Array.from({ length: lobes }, (_, index) => {
    const [x, y] = polar(9.4, ((index + 0.5) / lobes) * Math.PI * 2 - Math.PI / 2);
    return `Q${at([x + 10, y + 10])} ${at(corner(index + 1))}`;
  });
  return `M${at(corner(0))}${curves.join('')}Z`;
}

/** The two strokes of the W pressed into every seal, the front one last. */
export const MONOGRAM = {
  back: 'M-3 -14 L12 15 L27 -14',
  front: 'M-27 -14 L-12 15 L3 -14',
} as const;
