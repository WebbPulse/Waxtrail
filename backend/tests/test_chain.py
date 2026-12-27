"""The hash chain's canonical form, linking and verification, independent of storage."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
import rfc8785

from waxtrail.domains.events.chain import GENESIS_HASH, BrokenChainError, canonical, link, verify

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue


def chained(records: list[dict[str, JsonValue]]) -> list[dict[str, JsonValue]]:
    """Link plaintext records into a chain, adding `prev_hash` and `hash` to each.

    Args:
        records: The records in sequence order.

    Returns:
        Copies of the records, linked.
    """
    previous = GENESIS_HASH
    linked: list[dict[str, JsonValue]] = []
    for record in records:
        current = link(previous, record)
        linked.append({**record, "prev_hash": previous, "hash": current})
        previous = current
    return linked


def test_canonical_form_sorts_keys_and_drops_absent_and_unhashed_fields() -> None:
    """JCS orders keys by code point; None, absent and non-hashed fields are left out."""
    record: dict[str, JsonValue] = {
        "seq": 1,
        "action": "issue.updated",
        "reason": None,
        "hash": "ignored",
        "actor_id": "ignored",
        "actor": {"kind": "user", "id": "usr_1"},
    }

    assert canonical(record) == b'{"action":"issue.updated","actor":{"id":"usr_1","kind":"user"},"seq":1}'


def test_canonical_form_follows_rfc_8785_numbers_and_strings() -> None:
    """Numbers use the ECMAScript form and non-ASCII text is written raw, not escaped."""
    record: dict[str, JsonValue] = {"payload": {"whole": 1.0, "big": 1e21, "small": 1e-7, "text": "café\n"}}

    assert canonical(record) == '{"payload":{"big":1e+21,"small":1e-7,"text":"café\\n","whole":1}}'.encode()


def test_canonical_form_refuses_an_integer_it_cannot_represent_exactly() -> None:
    """An integer past 2**53 - 1 cannot be canonicalised, which validation rejects up front."""
    with pytest.raises(rfc8785.CanonicalizationError):
        canonical({"payload": {"n": 2**53}})


def test_link_is_sha256_of_the_previous_hash_bytes_then_the_canonical_record() -> None:
    """The first event links to 32 zero bytes."""
    record: dict[str, JsonValue] = {"seq": 1, "id": "evt_1"}
    expected = hashlib.sha256(bytes(32) + b'{"id":"evt_1","seq":1}').hexdigest()

    assert link(GENESIS_HASH, record) == expected
    assert (
        link(expected, {"seq": 2, "id": "evt_2"})
        == hashlib.sha256(bytes.fromhex(expected) + b'{"id":"evt_2","seq":2}').hexdigest()
    )


def test_link_refuses_a_previous_hash_of_the_wrong_length() -> None:
    """A truncated `prev_hash` is a bug, not a hash."""
    with pytest.raises(ValueError, match="32 bytes"):
        link("00", {"seq": 1})


def test_verify_accepts_an_unbroken_chain_and_returns_its_last_hash() -> None:
    """Contiguous, correctly linked records verify."""
    records = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 4)])

    assert verify(records) == records[-1]["hash"]
    assert verify([]) == GENESIS_HASH


@pytest.mark.parametrize(
    ("tamper", "broken_at"),
    [
        (lambda records: records[1].update(id="evt_forged"), 2),
        (lambda records: records.pop(1), 3),
        (lambda records: records[2].update(prev_hash=GENESIS_HASH), 3),
    ],
    ids=["edited-field", "deleted-event", "relinked-event"],
)
def test_verify_reports_the_first_record_that_does_not_link(
    tamper: Callable[[list[dict[str, JsonValue]]], object], broken_at: int
) -> None:
    """Editing, deleting or relinking an event breaks the chain at that point."""
    records = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 5)])
    tamper(records)

    with pytest.raises(BrokenChainError) as broken:
        verify(records)

    assert broken.value.seq == broken_at


def test_verify_starts_at_the_given_sequence() -> None:
    """A suffix verifies from its own start, and a chain that skips its first event does not."""
    records = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 5)])
    first_hash = str(records[0]["hash"])

    assert verify(records[1:], start_seq=2, start_hash=first_hash) == records[-1]["hash"]
    with pytest.raises(BrokenChainError) as broken:
        verify(records[1:], start_hash=first_hash)
    assert broken.value.seq == 2


@dataclass(frozen=True)
class Head:
    """A chain end to verify against."""

    seq: int
    hash: str


def test_verify_refuses_a_chain_that_stops_short_of_the_expected_head() -> None:
    """Dropping the newest events leaves an unbroken chain, which only the expected head exposes."""
    records = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 5)])
    head = Head(seq=4, hash=str(records[-1]["hash"]))

    assert verify(records, expected_head=head) == head.hash
    assert verify(records[:-1]) == records[-2]["hash"]
    with pytest.raises(BrokenChainError, match="expected head"):
        verify(records[:-1], expected_head=head)
    with pytest.raises(BrokenChainError, match="expected head"):
        verify([], expected_head=head)


def test_a_broken_link_names_the_hash_expected_and_the_hash_found() -> None:
    """Each kind of break carries the two hashes that disagree, so a report can show them."""
    records = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 4)])
    computed = str(records[1]["hash"])
    records[1]["hash"] = "0" * 64

    with pytest.raises(BrokenChainError) as edited:
        verify(records)
    assert (edited.value.seq, edited.value.expected_hash, edited.value.actual_hash) == (2, computed, "0" * 64)

    relinked = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 4)])
    relinked[2]["prev_hash"] = GENESIS_HASH
    with pytest.raises(BrokenChainError) as broken:
        verify(relinked)
    assert (broken.value.seq, broken.value.expected_hash, broken.value.actual_hash) == (
        3,
        relinked[1]["hash"],
        GENESIS_HASH,
    )

    short = chained([{"seq": seq, "id": f"evt_{seq}"} for seq in range(1, 4)])
    head = Head(seq=3, hash=str(short[-1]["hash"]))
    with pytest.raises(BrokenChainError) as truncated:
        verify(short[:-1], expected_head=head)
    assert (truncated.value.expected_hash, truncated.value.actual_hash) == (head.hash, short[1]["hash"])
