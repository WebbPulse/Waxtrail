/**
 * Finding where two hashes part.
 */

/**
 * Finds the first digit at which two hashes differ.
 *
 * @param one - A hash.
 * @param other - The hash to compare it with.
 * @returns The digit's index, or null when the hashes are the same.
 */
export function firstDifference(one: string, other: string): number | null {
  const length = Math.max(one.length, other.length);
  for (let index = 0; index < length; index += 1) {
    if (one.charAt(index) !== other.charAt(index)) {
      return index;
    }
  }
  return null;
}
