"""The RFC 9162 (Certificate Transparency v2) Merkle tree over SHA-256.

A leaf's hash is `SHA-256(0x00 || data)` and an interior node's is
`SHA-256(0x01 || left || right)`, so a leaf can never be passed off as a node. A tree of
`n > 1` leaves splits at the largest power of two below `n`: the left subtree is always
complete and the right holds the rest, so an odd leaf is promoted rather than duplicated
and no two different leaf lists share a root. The empty tree's root is `SHA-256("")`.

Everything here works on leaf hashes rather than leaf data, so a leaf whose data must not
be kept, such as a shredded tenant's, still takes part as its hash alone.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

LEAF_PREFIX: Final = b"\x00"
"""The domain-separation byte in front of a leaf's data."""

NODE_PREFIX: Final = b"\x01"
"""The domain-separation byte in front of two child hashes."""

HASH_BYTES: Final = 32
"""The length of a SHA-256 digest."""


def leaf_hash(data: bytes) -> bytes:
    """Hash one leaf's data.

    Args:
        data: The leaf's data.

    Returns:
        `SHA-256(0x00 || data)`.
    """
    return hashlib.sha256(LEAF_PREFIX + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    """Hash two child nodes into their parent.

    Args:
        left: The left child's hash.
        right: The right child's hash.

    Returns:
        `SHA-256(0x01 || left || right)`.
    """
    return hashlib.sha256(NODE_PREFIX + left + right).digest()


def _split(size: int) -> int:
    """Find where a tree of `size > 1` leaves splits.

    Args:
        size: The number of leaves, at least two.

    Returns:
        The largest power of two strictly below `size`.
    """
    return 1 << ((size - 1).bit_length() - 1)


def _subtree_root(leaves: Sequence[bytes]) -> bytes:
    """Compute the root of a non-empty list of leaf hashes.

    Args:
        leaves: The leaf hashes, at least one.

    Returns:
        The subtree's root hash.
    """
    if len(leaves) == 1:
        return leaves[0]
    split = _split(len(leaves))
    return node_hash(_subtree_root(leaves[:split]), _subtree_root(leaves[split:]))


def _check_hashes(leaves: Sequence[bytes]) -> None:
    """Refuse anything that is not a list of SHA-256 digests.

    Args:
        leaves: The leaf hashes.

    Raises:
        ValueError: When a leaf hash is not 32 bytes.
    """
    for index, leaf in enumerate(leaves):
        if len(leaf) != HASH_BYTES:
            msg = f"leaf {index} is {len(leaf)} bytes, not a {HASH_BYTES}-byte hash."
            raise ValueError(msg)


def tree_root(leaves: Sequence[bytes]) -> bytes:
    """Compute the Merkle tree hash of an ordered list of leaf hashes.

    Args:
        leaves: The leaf hashes, in tree order.

    Returns:
        The root hash; `SHA-256("")` for no leaves.

    Raises:
        ValueError: When a leaf hash is not 32 bytes.
    """
    _check_hashes(leaves)
    if not leaves:
        return hashlib.sha256(b"").digest()
    return _subtree_root(leaves)


def _path(leaves: Sequence[bytes], index: int) -> list[bytes]:
    """Build the audit path of one leaf within a non-empty subtree.

    Args:
        leaves: The subtree's leaf hashes, at least one.
        index: The leaf's position within the subtree.

    Returns:
        The sibling hashes from the leaf up to the subtree root.
    """
    if len(leaves) == 1:
        return []
    split = _split(len(leaves))
    if index < split:
        return [*_path(leaves[:split], index), _subtree_root(leaves[split:])]
    return [*_path(leaves[split:], index - split), _subtree_root(leaves[:split])]


def inclusion_proof(leaves: Sequence[bytes], index: int) -> tuple[bytes, ...]:
    """Build the inclusion proof (audit path) for one leaf.

    Args:
        leaves: Every leaf hash in the tree, in tree order.
        index: The position of the leaf to prove.

    Returns:
        The sibling hashes from the leaf up to the root.

    Raises:
        IndexError: When `index` is not a leaf of the tree.
        ValueError: When a leaf hash is not 32 bytes.
    """
    _check_hashes(leaves)
    if not 0 <= index < len(leaves):
        msg = f"leaf index {index} is outside a tree of {len(leaves)} leaves."
        raise IndexError(msg)
    return tuple(_path(leaves, index))


def verify_inclusion(leaf: bytes, index: int, size: int, proof: Sequence[bytes], root: bytes) -> bool:
    """Check that a leaf hash sits at `index` in the tree of `size` leaves with this root.

    This is the verification algorithm of RFC 9162 section 2.1.3.2.

    Args:
        leaf: The leaf's hash.
        index: The leaf's claimed position.
        size: The tree's leaf count.
        proof: The audit path, from the leaf up.
        root: The root hash it must reach.

    Returns:
        True only when the path leads from the leaf to exactly that root.
    """
    if not 0 <= index < size:
        return False
    node = index
    last = size - 1
    computed = leaf
    for sibling in proof:
        if last == 0:
            return False
        if node % 2 == 1 or node == last:
            computed = node_hash(sibling, computed)
            if node % 2 == 0:
                while node % 2 == 0 and node != 0:
                    node >>= 1
                    last >>= 1
        else:
            computed = node_hash(computed, sibling)
        node >>= 1
        last >>= 1
    return last == 0 and computed == root
