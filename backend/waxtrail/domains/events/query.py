"""List one organization's events by actor, action, target and time, newest first.

Every query reads one of four sparse indexes, each partitioned by tenant and organization
and sorted by `event_time`: the most selective one the filters allow, with the remaining
filters applied to its projected summary attributes. A page is read until it holds the
requested number of events or a read budget runs out, and the events on it are then read
whole and opened, so each one is returned as it was recorded.

A cursor is sealed under the tenant's key and bound to the organization and filters it was
issued for, so it is opaque, cannot be forged, and cannot be replayed against another
tenant, organization or filter set.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, ConditionBase, Key
from webbpulse.listing import ListTotal, count_within_budget
from webbpulse.tenancy import OrgKeyMissing, OrgShredded
from webbpulse.tenancy.sealed import EnvelopeOpenFailed, InvalidEnvelope

from waxtrail.db import (
    ACTION_PK,
    ACTOR_PK,
    BY_ACTION,
    BY_ACTOR,
    BY_ORGANIZATION,
    BY_TARGET,
    EVENT_TIME,
    ORGANIZATION_PK,
    TARGET_PK,
)
from waxtrail.domains.events.store import (
    EVENT_PURPOSE,
    DerivedAttributeMismatchError,
    action_partition,
    actor_partition,
    event_bindings,
    event_sk,
    iso,
    open_record,
    organization_partition,
    stream_pk,
    target_partition,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    from pydantic import JsonValue
    from webbpulse.dynamodb import Repository

    from waxtrail.sealing import SealingKeyring

CURSOR_PURPOSE: Final = "cursor"
"""The purpose a cursor is sealed under, so no other sealed value opens as one."""

DEFAULT_LIMIT: Final = 50
"""Events on a page when the caller does not say."""

MAX_LIMIT: Final = 100
"""The most events on one page, one `BatchGetItem` of full items."""

READ_BUDGET: Final = 1000
"""The most index entries one page reads before it stops and hands back a cursor."""

COUNT_PAGE_BUDGET: Final = 3
"""The most index pages, up to 1 MB each, one count reads before it answers a lower bound."""

INDEX_PARTITIONS: Final = {
    BY_ORGANIZATION: ORGANIZATION_PK,
    BY_ACTOR: ACTOR_PK,
    BY_ACTION: ACTION_PK,
    BY_TARGET: TARGET_PK,
}
"""Each query index and the attribute it is partitioned on."""


class InvalidCursorError(ValueError):
    """A cursor that does not open, or was issued for another organization or filter set."""


class UnreadableEventError(RuntimeError):
    """A listed event that does not open or whose index attributes disagree with its record."""

    def __init__(self, event_id: str | None, seq: int) -> None:
        """Name the event.

        Args:
            event_id: The event's id, when its item carries one.
            seq: The event's stream sequence.
        """
        super().__init__(f"event at seq {seq} failed its integrity check")
        self.event_id = event_id
        self.seq = seq


@dataclass(frozen=True)
class EventFilter:
    """What to list: one organization's events, narrowed by any of the other fields.

    Attributes:
        organization_id: The organization.
        actor_id: Only events by this actor.
        action: Only events of this action.
        target_type: Only events on targets of this type.
        target_id: Only events on this target; needs `target_type`.
        occurred_from: Only events that occurred at or after this moment.
        occurred_before: Only events that occurred before this moment.
    """

    organization_id: str
    actor_id: str | None = None
    action: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    occurred_from: datetime | None = None
    occurred_before: datetime | None = None


@dataclass(frozen=True)
class EventPage:
    """One page of events, newest first.

    Attributes:
        events: Each event's record as it was recorded, with its `seq`, `prev_hash` and `hash`.
        cursor: Where the next page starts, or None when there are no more events.
    """

    events: list[dict[str, JsonValue]]
    cursor: str | None


@dataclass(frozen=True)
class _Plan:
    """The index a filter set reads and how.

    Attributes:
        index: The index name.
        partition: The index's partition key value.
        key_condition: The partition and time range condition.
        filter_expression: The filters the index key does not cover, or None.
    """

    index: str
    partition: str
    key_condition: ConditionBase
    filter_expression: ConditionBase | None


def _index(tenant_id: str, filters: EventFilter) -> tuple[str, str]:
    """Choose the most selective index a filter set allows.

    A target is narrower than an actor, and an actor narrower than an action, so the index
    follows that order and the organization index is the fallback.

    Args:
        tenant_id: The caller's tenant, which every partition key starts with.
        filters: The filters.

    Returns:
        The index name and its partition key value.
    """
    org = filters.organization_id
    if filters.target_type is not None and filters.target_id is not None:
        return BY_TARGET, target_partition(tenant_id, org, filters.target_type, filters.target_id)
    if filters.actor_id is not None:
        return BY_ACTOR, actor_partition(tenant_id, org, filters.actor_id)
    if filters.action is not None:
        return BY_ACTION, action_partition(tenant_id, org, filters.action)
    return BY_ORGANIZATION, organization_partition(tenant_id, org)


def _remaining(filters: EventFilter, index: str) -> ConditionBase | None:
    """Build the filter expression for the filters an index key does not cover.

    Args:
        filters: The filters.
        index: The chosen index.

    Returns:
        The expression over the index's projected attributes, or None when the key covers all.
    """
    covered = {BY_ACTOR: "actor_id", BY_ACTION: "action", BY_TARGET: "target_type"}.get(index)
    wanted = {"actor_id": filters.actor_id, "action": filters.action, "target_type": filters.target_type}
    expression: ConditionBase | None = None
    for name, value in wanted.items():
        if value is None or name == covered:
            continue
        part = Attr(name).eq(value)
        expression = part if expression is None else expression & part
    return expression


def _time_range(partition: ConditionBase, filters: EventFilter) -> ConditionBase:
    """Add the time range to an index partition condition.

    `event_time` is `<occurred_at>#<id>`, so `between(from, to)` holds every event at or
    after `from` and none at `to`: such an event's key is `to` followed by `#`.

    Args:
        partition: The partition condition.
        filters: The filters.

    Returns:
        The key condition.
    """
    low = None if filters.occurred_from is None else iso(filters.occurred_from)
    high = None if filters.occurred_before is None else iso(filters.occurred_before)
    if low is not None and high is not None:
        return partition & Key(EVENT_TIME).between(low, high)
    if low is not None:
        return partition & Key(EVENT_TIME).gte(low)
    if high is not None:
        return partition & Key(EVENT_TIME).lt(high)
    return partition


def plan(tenant_id: str, filters: EventFilter) -> _Plan:
    """Choose the index a filter set reads and build its conditions.

    Args:
        tenant_id: The caller's tenant, which every partition key starts with.
        filters: The filters.

    Returns:
        The plan.

    Raises:
        ValueError: When `target_id` is given without `target_type`.
    """
    if filters.target_id is not None and filters.target_type is None:
        msg = "target_id needs target_type"
        raise ValueError(msg)
    index, partition = _index(tenant_id, filters)
    return _Plan(
        index=index,
        partition=partition,
        key_condition=_time_range(Key(INDEX_PARTITIONS[index]).eq(partition), filters),
        filter_expression=_remaining(filters, index),
    )


def filters_fingerprint(filters: EventFilter) -> str:
    """Digest a filter set, so a cursor only resumes the listing it came from.

    Args:
        filters: The filters.

    Returns:
        The SHA-256 hex digest of the filters' canonical JSON.
    """
    shape = {
        "actor_id": filters.actor_id,
        "action": filters.action,
        "target_type": filters.target_type,
        "target_id": filters.target_id,
        "occurred_from": None if filters.occurred_from is None else iso(filters.occurred_from),
        "occurred_before": None if filters.occurred_before is None else iso(filters.occurred_before),
    }
    return hashlib.sha256(json.dumps(shape, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _key_attributes(index: str) -> tuple[str, ...]:
    """Name the attributes of an index's `LastEvaluatedKey`.

    Args:
        index: The index name.

    Returns:
        The table and index key attributes.
    """
    return ("PK", "SK", INDEX_PARTITIONS[index], EVENT_TIME)


def _position(item: Mapping[str, object]) -> int:
    """Read an item's stream sequence from its sort key.

    Args:
        item: An event item or index entry.

    Returns:
        The sequence, or 0 when the sort key is not an event's.
    """
    sk = item.get("SK")
    if not isinstance(sk, str) or not sk.startswith("E#") or not sk[2:].isdigit():
        return 0
    return int(sk[2:])


class EventQuery:
    """Lists an organization's events through the query indexes, or reads one by its sequence."""

    def __init__(
        self,
        repository: Repository,
        keyring: SealingKeyring,
        *,
        read_budget: int = READ_BUDGET,
        count_page_budget: int = COUNT_PAGE_BUDGET,
        count_page_size: int | None = None,
    ) -> None:
        """Bind the query to the event table and the tenant keyring.

        Args:
            repository: The event table.
            keyring: Opens events and seals cursors.
            read_budget: The most index entries one page reads.
            count_page_budget: The most index pages one count reads.
            count_page_size: The most index entries on one counted page, or None for DynamoDB's 1 MB.
        """
        self._repo = repository
        self._keyring = keyring
        self._read_budget = read_budget
        self._count_page_budget = count_page_budget
        self._count_page_size = count_page_size

    def list_events(
        self,
        tenant_id: str,
        filters: EventFilter,
        *,
        limit: int = DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> EventPage:
        """List one page of events, newest first.

        Args:
            tenant_id: The caller's tenant; no other tenant's events can be read.
            filters: What to list.
            limit: The most events on the page, at most `MAX_LIMIT`.
            cursor: Where to resume, from a previous page of the same listing.

        Returns:
            The page and, when more events may follow, the cursor to the next one.

        Raises:
            InvalidCursorError: When the cursor does not open for this listing.
            OrgShredded: When the tenant was shredded.
            UnreadableEventError: When a listed event fails its integrity check.
        """
        chosen = plan(tenant_id, filters)
        fingerprint = filters_fingerprint(filters)
        start = None if cursor is None else self._open_cursor(tenant_id, filters, chosen, fingerprint, cursor)
        entries, next_key = self._entries(chosen, min(limit, MAX_LIMIT), start)
        events = self._events(tenant_id, filters.organization_id, entries)
        sealed = None if next_key is None else self._seal_cursor(tenant_id, filters, chosen, fingerprint, next_key)
        return EventPage(events=events, cursor=sealed)

    def count_events(self, tenant_id: str, filters: EventFilter) -> ListTotal:
        """Count the events a filter set lists, on the same index and conditions as the listing.

        DynamoDB counts the entries without returning them. The walk is bounded, so a very
        large listing answers how many events it is known to hold at least.

        Args:
            tenant_id: The caller's tenant; no other tenant's events are counted.
            filters: What to count.

        Returns:
            The total, exact or a lower bound.

        Raises:
            OrgShredded: When the tenant was shredded.
        """
        try:
            self._keyring.require_live(tenant_id)
        except OrgShredded:
            raise
        except OrgKeyMissing:
            return ListTotal.exact(0)
        chosen = plan(tenant_id, filters)
        pages = self._repo.count_pages(
            chosen.key_condition,
            page_size=self._count_page_size,
            index_name=chosen.index,
            filter_expression=chosen.filter_expression,
        )
        return count_within_budget(pages, max_pages=self._count_page_budget)

    def read_event(self, tenant_id: str, organization_id: str, seq: int) -> dict[str, JsonValue] | None:
        """Read one event by its position in an organization's stream.

        Args:
            tenant_id: The caller's tenant; no other tenant's events can be read.
            organization_id: The organization whose stream holds the event.
            seq: The event's sequence.

        Returns:
            The opened record, or None when the stream has no event at that sequence.

        Raises:
            OrgShredded: When the tenant was shredded.
            UnreadableEventError: When the event fails its integrity check.
        """
        pk = stream_pk(tenant_id, organization_id)
        item = self._repo.get({"PK": pk, "SK": event_sk(seq)}, consistent=True)
        if item is None:
            return None
        return self._open(pk, item, self._keyring.opener(tenant_id, purpose=EVENT_PURPOSE))

    def _entries(
        self, chosen: _Plan, limit: int, start: dict[str, str] | None
    ) -> tuple[list[dict[str, object]], dict[str, str] | None]:
        """Read index entries until the page is full, the index ends or the budget runs out.

        Args:
            chosen: The plan.
            limit: The most entries to return.
            start: The key to resume after, or None to start at the newest event.

        Returns:
            The entries, newest first, and the key to resume after, or None at the end.
        """
        attributes = _key_attributes(chosen.index)
        entries: list[dict[str, object]] = []
        read = 0
        while True:
            wanted = limit - len(entries)
            page = self._repo.query(
                chosen.key_condition,
                index_name=chosen.index,
                filter_expression=chosen.filter_expression,
                limit=min(self._read_budget - read, wanted if chosen.filter_expression is None else MAX_LIMIT),
                start_key=start,
                ascending=False,
            )
            read += page.scanned_count
            taken = [dict(item) for item in page.items[:wanted]]
            entries.extend(taken)
            if len(entries) == limit:
                more = len(taken) < len(page.items) or page.last_evaluated_key is not None
                return entries, {name: str(entries[-1][name]) for name in attributes} if more else None
            if page.last_evaluated_key is None:
                return entries, None
            start = {name: str(page.last_evaluated_key[name]) for name in attributes}
            if read >= self._read_budget:
                return entries, start

    def _events(
        self, tenant_id: str, organization_id: str, entries: Sequence[Mapping[str, object]]
    ) -> list[dict[str, JsonValue]]:
        """Read listed events whole and open them, keeping the listing's order.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            entries: The index entries, newest first.

        Returns:
            Each event's opened record; an event removed since it was listed is left out.

        Raises:
            OrgShredded: When the tenant was shredded.
            UnreadableEventError: When an event does not open or its index attributes disagree.
        """
        if not entries:
            return []
        pk = stream_pk(tenant_id, organization_id)
        items = {
            _position(item): item
            for item in self._repo.batch_get([{"PK": pk, "SK": str(entry["SK"])} for entry in entries])
        }
        open_sealed = self._keyring.opener(tenant_id, purpose=EVENT_PURPOSE)
        return [
            self._open(pk, items[position], open_sealed)
            for position in (_position(entry) for entry in entries)
            if position in items
        ]

    @staticmethod
    def _open(
        pk: str, item: Mapping[str, object], open_sealed: Callable[[str, Mapping[str, str]], bytes]
    ) -> dict[str, JsonValue]:
        """Open one event item into its record.

        Args:
            pk: The stream partition key.
            item: The stored item.
            open_sealed: Opens one sealed value for the tenant.

        Returns:
            The record.

        Raises:
            UnreadableEventError: When it does not open or its index attributes disagree.
        """
        position = _position(item)
        event_id = item.get("id")
        named = event_id if isinstance(event_id, str) else None
        try:
            return open_record(item, open_sealed(str(item.get("sealed", "")), event_bindings(pk, position)))
        except OrgShredded:
            raise
        except (EnvelopeOpenFailed, InvalidEnvelope, DerivedAttributeMismatchError, TypeError, ValueError) as error:
            raise UnreadableEventError(named, position) from error

    @staticmethod
    def _bindings(filters: EventFilter, chosen: _Plan, fingerprint: str) -> dict[str, str]:
        """Name what a cursor is bound to.

        Args:
            filters: The filters.
            chosen: The plan.
            fingerprint: The filters' fingerprint.

        Returns:
            The organization, index and filters, bound into the cursor's additional data.
        """
        return {"organization_id": filters.organization_id, "index": chosen.index, "filters": fingerprint}

    def _seal_cursor(
        self, tenant_id: str, filters: EventFilter, chosen: _Plan, fingerprint: str, key: Mapping[str, str]
    ) -> str:
        """Seal the key a listing resumes after into an opaque cursor.

        Args:
            tenant_id: The tenant.
            filters: The filters.
            chosen: The plan.
            fingerprint: The filters' fingerprint.
            key: The key to resume after.

        Returns:
            The cursor: the sealed key's SealedSecret v1 JSON, unpadded base64url so it
            travels in a query string.
        """
        plaintext = json.dumps(dict(key), sort_keys=True, separators=(",", ":")).encode()
        sealed = self._keyring.encrypt(
            tenant_id,
            plaintext,
            purpose=CURSOR_PURPOSE,
            bindings=self._bindings(filters, chosen, fingerprint),
            create=False,
        )
        return base64.urlsafe_b64encode(sealed.encode()).rstrip(b"=").decode("ascii")

    def _open_cursor(
        self, tenant_id: str, filters: EventFilter, chosen: _Plan, fingerprint: str, cursor: str
    ) -> dict[str, str]:
        """Open a cursor and check it resumes this listing.

        Args:
            tenant_id: The tenant.
            filters: The filters.
            chosen: The plan.
            fingerprint: The filters' fingerprint.
            cursor: The cursor.

        Returns:
            The key to resume after.

        Raises:
            InvalidCursorError: When it does not open, or names a key outside this listing.
            OrgShredded: When the tenant was shredded.
        """
        try:
            sealed = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
            plaintext = self._keyring.decrypt(
                tenant_id, sealed, purpose=CURSOR_PURPOSE, bindings=self._bindings(filters, chosen, fingerprint)
            )
        except OrgShredded:
            raise
        except (OrgKeyMissing, EnvelopeOpenFailed, InvalidEnvelope, ValueError) as error:
            msg = "cursor does not resume this listing"
            raise InvalidCursorError(msg) from error
        try:
            key = json.loads(plaintext)
        except ValueError as error:
            msg = "cursor is not a key"
            raise InvalidCursorError(msg) from error
        attributes = _key_attributes(chosen.index)
        if (
            not isinstance(key, dict)
            or set(key) != set(attributes)
            or not all(isinstance(value, str) for value in key.values())
            or key[INDEX_PARTITIONS[chosen.index]] != chosen.partition
            or key["PK"] != stream_pk(tenant_id, filters.organization_id)
        ):
            msg = "cursor names a key outside this listing"
            raise InvalidCursorError(msg)
        return {str(name): str(value) for name, value in key.items()}
