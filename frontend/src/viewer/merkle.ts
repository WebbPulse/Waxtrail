/**
 * Recomputes a Merkle inclusion proof in the browser, the way the API's
 * `merkle.py` does: RFC 9162 over SHA-256.
 */

import type { InclusionProof } from '../api/schemas';
import { canonicalJson, fromHex, sha256Hex } from './hash';

/** The byte in front of a leaf's data, so a leaf never passes for a node. */
const LEAF_PREFIX = 0;

/** The byte in front of two child hashes. */
const NODE_PREFIX = 1;

/**
 * Hashes the stream head a leaf stands for.
 *
 * @param leaf - The leaf, with the head it names.
 * @returns The leaf's hash, in hexadecimal.
 */
export function leafHash({
  tenant_id,
  organization_id,
  seq,
  hash,
}: InclusionProof['leaf']): Promise<string> {
  const data = new TextEncoder().encode(canonicalJson({ tenant_id, organization_id, seq, hash }));
  return sha256Hex(Uint8Array.of(LEAF_PREFIX), data);
}

/**
 * Hashes two child nodes into their parent.
 *
 * @param left - The left child's hash, in hexadecimal.
 * @param right - The right child's hash, in hexadecimal.
 * @returns The parent's hash, in hexadecimal.
 */
export function nodeHash(left: string, right: string): Promise<string> {
  return sha256Hex(Uint8Array.of(NODE_PREFIX), fromHex(left), fromHex(right));
}

/**
 * Follows a proof from its leaf's own fields up to a root, by the verification
 * algorithm of RFC 9162 section 2.1.3.2. The leaf hash the proof claims is not used.
 *
 * @param proof - The proof.
 * @returns The root the path leads to, or null when the path does not fit a tree of its size.
 */
export async function computeRoot(proof: InclusionProof): Promise<string | null> {
  let node = proof.leaf_index;
  let last = proof.tree_size - 1;
  if (node > last) {
    return null;
  }
  let computed = await leafHash(proof.leaf);
  for (const sibling of proof.path) {
    if (last === 0) {
      return null;
    }
    if (node % 2 === 1 || node === last) {
      computed = await nodeHash(sibling, computed);
      while (node % 2 === 0 && node !== 0) {
        node /= 2;
        last = Math.floor(last / 2);
      }
    } else {
      computed = await nodeHash(computed, sibling);
    }
    node = Math.floor(node / 2);
    last = Math.floor(last / 2);
  }
  return last === 0 ? computed : null;
}
