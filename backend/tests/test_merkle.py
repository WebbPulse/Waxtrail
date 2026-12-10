"""The Merkle tree matches RFC 9162 and its inclusion proofs verify only what they should."""

from __future__ import annotations

import hashlib

import pytest

from waxtrail.merkle import inclusion_proof, leaf_hash, node_hash, tree_root, verify_inclusion

RFC6962_LEAVES = (
    b"",
    bytes.fromhex("00"),
    bytes.fromhex("10"),
    bytes.fromhex("2021"),
    bytes.fromhex("3031"),
    bytes.fromhex("40414243"),
    bytes.fromhex("5051525354555657"),
    bytes.fromhex("606162636465666768696a6b6c6d6e6f"),
)
"""The leaf inputs of the Certificate Transparency reference test vectors."""

RFC6962_ROOTS = (
    "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
    "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
    "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
    "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
    "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
    "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
    "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
    "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
)
"""The reference roots of the first one to eight of those leaves."""

LEAVES = [leaf_hash(data) for data in RFC6962_LEAVES]


def test_the_empty_tree_hashes_the_empty_string() -> None:
    """No leaves give `SHA-256("")`, the RFC 9162 empty tree hash."""
    assert tree_root([]).hex() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


@pytest.mark.parametrize("size", range(1, 9))
def test_roots_match_the_reference_vectors(size: int) -> None:
    """Every size from one to eight leaves, odd ones included, gives the reference root."""
    assert tree_root(LEAVES[:size]).hex() == RFC6962_ROOTS[size - 1]


def test_a_single_leaf_is_its_own_root() -> None:
    """One leaf's tree is just its domain-separated leaf hash."""
    assert tree_root([LEAVES[0]]) == hashlib.sha256(b"\x00").digest()


def test_an_odd_leaf_is_promoted_not_duplicated() -> None:
    """Three leaves split as two and one; duplicating the last would give another root."""
    a, b, c = LEAVES[:3]

    assert tree_root([a, b, c]) == node_hash(node_hash(a, b), c)
    assert tree_root([a, b, c]) != tree_root([a, b, c, c])


def test_leaves_and_nodes_are_domain_separated() -> None:
    """An interior node's hash cannot be presented as a leaf of a smaller tree."""
    a, b = LEAVES[:2]

    assert tree_root([node_hash(a, b)]) == node_hash(a, b)
    assert leaf_hash(a + b) != node_hash(a, b)


@pytest.mark.parametrize("size", range(1, 9))
def test_every_leaf_proves_into_its_root(size: int) -> None:
    """Each leaf's audit path leads to the root, for every tree size up to eight."""
    leaves = LEAVES[:size]
    root = tree_root(leaves)

    for index in range(size):
        assert verify_inclusion(leaves[index], index, size, inclusion_proof(leaves, index), root)


def test_the_audit_path_matches_the_reference() -> None:
    """Leaf 0 of eight has the CT reference audit path."""
    assert [node.hex() for node in inclusion_proof(LEAVES, 0)] == [
        "96a296d224f285c67bee93c30f8a309157f0daa35dc5b87e410b78630a09cfc7",
        "5f083f0a1a33ca076a95279832580db3e0ef4584bdff1f54c8a360f50de3031e",
        "6b47aaf29ee3c2af9af889bc1fb9254dabd31177f16232dd6aab035ca39bf6e4",
    ]


def test_a_tampered_leaf_does_not_verify() -> None:
    """Changing the leaf's data breaks the path to the root."""
    root = tree_root(LEAVES[:5])
    proof = inclusion_proof(LEAVES[:5], 2)

    assert not verify_inclusion(leaf_hash(b"\x11"), 2, 5, proof, root)


def test_a_proof_does_not_verify_at_another_position_or_size() -> None:
    """A path is bound to its index and its tree size."""
    leaves = LEAVES[:7]
    root = tree_root(leaves)
    proof = inclusion_proof(leaves, 6)

    assert not verify_inclusion(leaves[6], 5, 7, proof, root)
    assert not verify_inclusion(leaves[6], 6, 8, proof, root)
    assert not verify_inclusion(leaves[6], 7, 7, proof, root)


def test_a_truncated_or_padded_proof_does_not_verify() -> None:
    """Dropping or adding a sibling never reaches the root."""
    leaves = LEAVES[:6]
    root = tree_root(leaves)
    proof = inclusion_proof(leaves, 1)

    assert not verify_inclusion(leaves[1], 1, 6, proof[:-1], root)
    assert not verify_inclusion(leaves[1], 1, 6, (*proof, LEAVES[7]), root)


def test_proofs_refuse_an_index_outside_the_tree() -> None:
    """Asking for a leaf the tree does not have is an error, not an empty path."""
    with pytest.raises(IndexError):
        inclusion_proof(LEAVES[:3], 3)


def test_leaf_hashes_must_be_sha256_digests() -> None:
    """Raw data passed where a leaf hash belongs is refused."""
    with pytest.raises(ValueError, match="32-byte"):
        tree_root([b"short"])
