"""The per-stream hash chain that makes a stream tamper-evident.

Every event's `hash` is `SHA-256(prev_hash || JCS(record))`, hex encoded, where `prev_hash`
is the previous event's hash as raw bytes (32 zero bytes for a stream's first event) and
`JCS(record)` is the RFC 8785 canonical JSON of the event's hashed fields in plaintext.
Absent fields are left out rather than written as null, so adding an optional field to
the schema never changes the hash of an event that does not carry it.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Final, Protocol

import rfc8785

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from pydantic import JsonValue

HASH_BYTES: Final = 32
"""The length of a SHA-256 digest."""

GENESIS_HASH: Final = "00" * HASH_BYTES
"""The `prev_hash` of a stream's first event."""

HASHED_FIELDS: Final = (
    "schema_version",
    "tenant_id",
    "organization_id",
    "seq",
    "id",
    "idempotency_key",
    "occurred_at",
    "received_at",
    "action",
    "actor",
    "target",
    "context",
    "payload",
    "before",
    "after",
    "outcome",
    "dry_run",
    "reason",
)
"""The plaintext fields an event's hash covers, in no particular order; JCS sorts them."""


class ChainEnd(Protocol):
    """Where a chain is expected to end, such as a stream head or a checkpoint."""

    @property
    def seq(self) -> int:
        """The last sequence."""
        ...

    @property
    def hash(self) -> str:
        """The last event's hash."""
        ...


class BrokenChainError(ValueError):
    """A stream's stored events do not form one unbroken chain.

    Attributes:
        seq: The sequence of the first event that does not link.
        reason: What is wrong with it.
        expected_hash: The hash the event should carry, when a hash is what disagrees.
        actual_hash: The hash the event does carry, when a hash is what disagrees.
    """

    def __init__(
        self, seq: int, reason: str, *, expected_hash: str | None = None, actual_hash: str | None = None
    ) -> None:
        """Record where the chain breaks.

        Args:
            seq: The sequence of the first event that does not link.
            reason: What is wrong with it.
            expected_hash: The hash the event should carry, when a hash is what disagrees.
            actual_hash: The hash the event does carry, when a hash is what disagrees.
        """
        super().__init__(f"chain broken at seq {seq}: {reason}")
        self.seq = seq
        self.reason = reason
        self.expected_hash = expected_hash
        self.actual_hash = actual_hash


def canonical(record: Mapping[str, JsonValue]) -> bytes:
    """Serialise an event's hashed fields as RFC 8785 canonical JSON.

    Args:
        record: The event in plaintext, with at least the fields it carries from
            `HASHED_FIELDS`; anything else is ignored.

    Returns:
        The canonical UTF-8 bytes.

    Raises:
        rfc8785.CanonicalizationError: When a number cannot be represented exactly in
            JSON, such as an integer outside the IEEE 754 safe range.
    """
    hashed = {name: record[name] for name in HASHED_FIELDS if record.get(name) is not None}
    return rfc8785.dumps(hashed)


def link(prev_hash: str, record: Mapping[str, JsonValue]) -> str:
    """Compute an event's hash from its predecessor's.

    Args:
        prev_hash: The previous event's hash, or `GENESIS_HASH`.
        record: The event in plaintext.

    Returns:
        The event's hash, as 64 lower-case hex characters.

    Raises:
        ValueError: When `prev_hash` is not 32 bytes of hex.
    """
    previous = bytes.fromhex(prev_hash)
    if len(previous) != HASH_BYTES:
        msg = f"prev_hash must be {HASH_BYTES} bytes, got {len(previous)}."
        raise ValueError(msg)
    return hashlib.sha256(previous + canonical(record)).hexdigest()


def verify(
    records: Iterable[Mapping[str, JsonValue]],
    *,
    start_seq: int = 1,
    start_hash: str = GENESIS_HASH,
    expected_head: ChainEnd | None = None,
) -> str:
    """Check that plaintext events, in sequence order, form one unbroken chain.

    Each record carries its stored `seq`, `prev_hash` and `hash` alongside its hashed
    fields. The first record must be `start_seq`, sequences must be contiguous, each
    `prev_hash` must be the hash before it, and each `hash` must be what `link` computes.
    With `expected_head`, the chain must also end exactly there, so a truncated or
    extended stream does not verify.

    Args:
        records: The stream's events in ascending sequence order.
        start_seq: The sequence of the first record; 1 from the start.
        start_hash: The hash the first record links to; `GENESIS_HASH` from the start.
        expected_head: Where the chain must end, such as the stream head or a checkpoint.

    Returns:
        The last record's hash, or `start_hash` when there are none.

    Raises:
        BrokenChainError: At the first record that does not link, or at the end when the
            chain does not reach `expected_head`.
    """
    expected_prev = start_hash
    expected_seq = start_seq
    for record in records:
        seq = record.get("seq")
        if not isinstance(seq, int):
            raise BrokenChainError(-1, "record has no integer seq")
        if seq != expected_seq:
            raise BrokenChainError(seq, f"expected seq {expected_seq}")
        stored_prev = record.get("prev_hash")
        if stored_prev != expected_prev:
            raise BrokenChainError(
                seq,
                "prev_hash is not the previous hash",
                expected_hash=expected_prev,
                actual_hash=stored_prev if isinstance(stored_prev, str) else None,
            )
        computed = link(expected_prev, record)
        stored_hash = record.get("hash")
        if stored_hash != computed:
            raise BrokenChainError(
                seq,
                "hash does not match the record",
                expected_hash=computed,
                actual_hash=stored_hash if isinstance(stored_hash, str) else None,
            )
        expected_prev = computed
        expected_seq = seq + 1
    if expected_head is not None and (expected_head.seq, expected_head.hash) != (expected_seq - 1, expected_prev):
        raise BrokenChainError(
            expected_seq - 1,
            f"chain does not end at the expected head seq {expected_head.seq}",
            expected_hash=expected_head.hash,
            actual_hash=expected_prev,
        )
    return expected_prev
