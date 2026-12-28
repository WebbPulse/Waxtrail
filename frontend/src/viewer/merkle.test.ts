import { describe, expect, it } from 'vitest';

import { InclusionProofSchema } from '../api/schemas';
import { computeRoot } from './merkle';

/** Two proofs from one tree of five leaves, built by the backend's `prove`. The last leaf has no sibling until the top. */
const ANSWERS = [
  String.raw`{"date": "2026-12-26", "tree_size": 5, "leaf_index": 2, "leaf": {"leaf_hash": "b1def09f66076cde9cde6b854fa7f68bb9abffa9d2f0f02224f2b23d5ed98659", "tenant_id": "t_2", "organization_id": "org_2", "seq": 15, "hash": "3333333333333333333333333333333333333333333333333333333333333333", "shredded": false}, "leaf_hash": "b1def09f66076cde9cde6b854fa7f68bb9abffa9d2f0f02224f2b23d5ed98659", "path": ["f3ccff300b48cf8400e3564fba719a44e39db8c2e17a0cefcf076a2ef388521c", "bd60390bc1a8d55df2a5cb263c39c88d9a309a7e701fc4c17212ede9d462c5a1", "251cf70c8b70f94596fad459a63ba9939257d995ccea698e8e597745c826a0fe"], "root_hash": "0c8828ee0b86a353138f6d83116a74911cb52a6986e20eb32e40131ab2ac3b36"}`,
  String.raw`{"date": "2026-12-26", "tree_size": 5, "leaf_index": 4, "leaf": {"leaf_hash": "251cf70c8b70f94596fad459a63ba9939257d995ccea698e8e597745c826a0fe", "tenant_id": "t_4", "organization_id": "org_é", "seq": 29, "hash": "5555555555555555555555555555555555555555555555555555555555555555", "shredded": false}, "leaf_hash": "251cf70c8b70f94596fad459a63ba9939257d995ccea698e8e597745c826a0fe", "path": ["e31632290d06f1be8694dec1724525d58c2fe1e5fe31ce05a8798ddc64ead9ea"], "root_hash": "0c8828ee0b86a353138f6d83116a74911cb52a6986e20eb32e40131ab2ac3b36"}`,
];

/** The proofs with the root the backend computed. */
const PROOFS = ANSWERS.map((answer) => {
  const parsed: unknown = JSON.parse(answer);
  return InclusionProofSchema.extend({
    root_hash: InclusionProofSchema.shape.leaf.shape.hash,
  }).parse(parsed);
});

describe('recomputing a Merkle root', () => {
  it('agrees with the API for a middle leaf and an unpaired one', async () => {
    for (const proof of PROOFS) {
      expect(await computeRoot(proof)).toBe(proof.root_hash);
    }
  });

  it('leads elsewhere once any part of the proof changes', async () => {
    for (const proof of PROOFS) {
      const { leaf, path } = proof;
      const tampered = [
        { ...proof, leaf: { ...leaf, seq: leaf.seq + 1 } },
        { ...proof, leaf: { ...leaf, hash: 'f'.repeat(64) } },
        { ...proof, leaf: { ...leaf, tenant_id: 'another' } },
        { ...proof, path: ['f'.repeat(64), ...path.slice(1)] },
        { ...proof, path: path.slice(1) },
        { ...proof, path: [...path, 'f'.repeat(64)] },
        { ...proof, leaf_index: 1 },
        { ...proof, leaf_index: proof.tree_size },
      ];
      for (const wrong of tampered) {
        expect(await computeRoot(wrong)).not.toBe(proof.root_hash);
      }
    }
  });
});
