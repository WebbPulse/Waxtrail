"""The hash chain's canonical form, linking and verification, independent of storage."""

from __future__ import annotations

import hashlib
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
