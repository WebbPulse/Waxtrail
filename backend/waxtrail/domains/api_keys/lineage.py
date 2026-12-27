"""Find the API keys a revoked key leaves behind: every live key it minted, directly or not.

A key records its minter's id in `created_by`. A rotation's replacement records the key that
asked for the rotation instead, so a key that rotated itself appears as its own successor's
minter; that successor replaces it rather than descending from it, and is left alone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import datetime

    from webbpulse.identity.api_keys import ApiKeyRecord


def successors(record: ApiKeyRecord, by_id: Mapping[str, ApiKeyRecord]) -> set[str]:
    """Collect the ids of the keys that replaced a key, following each rotation.

    Args:
        record: The key to start from.
        by_id: Every key of the tenant by its id.

    Returns:
        The replacements' ids, without the key's own.
    """
    found: set[str] = set()
    following: ApiKeyRecord | None = record
    while following is not None and following.rotated_to and following.rotated_to not in found:
        found.add(following.rotated_to)
        following = by_id.get(following.rotated_to)
    return found


def minted_by(
    revoked: ApiKeyRecord, keys: Iterable[ApiKeyRecord], *, caller_id: str | None, now: datetime
) -> list[ApiKeyRecord]:
    """List the live keys descended from a key that is being revoked.

    The caller's own key is spared with everything it minted, so an admin can retire the key
    that minted theirs without locking the tenant out.

    Args:
        revoked: The key being revoked.
        keys: Every key of its tenant.
        caller_id: The id of the key making the request.
        now: When the request was made, to skip expired keys.

    Returns:
        The descendants that could still authenticate, nearest generation first.
    """
    records = list(keys)
    by_id = {record.revoke_handle: record for record in records}
    spared = successors(revoked, by_id) | {revoked.revoke_handle}
    if caller_id is not None:
        spared.add(caller_id)
    descendants: list[ApiKeyRecord] = []
    generation = {revoked.revoke_handle}
    while generation:
        children = [
            record for record in records if record.created_by in generation and record.revoke_handle not in spared
        ]
        descendants.extend(children)
        generation = {record.revoke_handle for record in children}
        spared |= generation
    return [record for record in descendants if record.is_usable(now=now)]
