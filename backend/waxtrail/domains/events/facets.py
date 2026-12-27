"""Which actions and target types an organization has recorded.

`GET /v1/events` matches filters exactly, so a caller choosing one needs the values that
exist. Ingest keeps one item per distinct value, `F#<tenant>#<org>` / `A#<action>` or
`T#<target type>`, written before the events that carry it: a value whose events then fail
to land is offered early rather than lost. Each value is put once, conditionally, and a
process remembers what it has already recorded so a repeated value costs no request.

Actions and target types are already plaintext query index keys, so this stores nothing
that is sealed elsewhere. An organization's values recorded before this existed appear
when they are next used.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed
from webbpulse.tenancy import OrgKeyMissing, OrgShredded

if TYPE_CHECKING:
    from collections.abc import Iterable

    from webbpulse.dynamodb import Item, Repository

    from waxtrail.domains.events.schema import ValidatedEvent
    from waxtrail.sealing import SealingKeyring

FACET_PREFIX: Final = "F#"
"""The partition-key prefix of an organization's recorded values."""

ACTION_PREFIX: Final = "A#"
"""The sort-key prefix of a recorded action."""

TARGET_TYPE_PREFIX: Final = "T#"
"""The sort-key prefix of a recorded target type."""

MAX_VALUES: Final = 500
"""The most actions, and the most target types, one answer lists."""

MAX_REMEMBERED: Final = 50_000
"""How many recorded values a process remembers before it starts over."""

type FacetKey = tuple[str, str]
"""A recorded value's partition and sort key."""


@dataclass(frozen=True, slots=True)
class Facets:
    """The values an organization can be filtered by.

    Attributes:
        actions: Its actions, in alphabetical order.
        target_types: Its target types, in alphabetical order.
        truncated: Whether either list stops at `MAX_VALUES` with more recorded.
    """

    actions: list[str]
    target_types: list[str]
    truncated: bool


def facet_pk(tenant_id: str, organization_id: str) -> str:
    """Build the partition key of an organization's recorded values.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        `F#<tenant>#<org>`.
    """
    return f"{FACET_PREFIX}{tenant_id}#{organization_id}"


def facet_item(key: FacetKey) -> Item:
    """Build the item that records one value.

    Args:
        key: Its partition and sort key.

    Returns:
        The item.
    """
    partition, sort_key = key
    return {"PK": partition, "SK": sort_key}


class FacetRecorder:
    """Records each distinct action and target type of an organization once."""

    def __init__(self, repository: Repository, remembered: set[FacetKey]) -> None:
        """Bind the recorder to the event table.

        Args:
            repository: The repository over the event table.
            remembered: The values already known to be recorded, extended as more are.
        """
        self._repo = repository
        self._remembered = remembered

    def record(self, tenant_id: str, organization_id: str, events: Iterable[ValidatedEvent]) -> None:
        """Record the events' actions and target types that are not recorded yet.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            events: The events about to be stored.
        """
        partition = facet_pk(tenant_id, organization_id)
        keys: set[FacetKey] = set()
        for validated in events:
            keys.add((partition, f"{ACTION_PREFIX}{validated.event.action}"))
            if validated.event.target is not None:
                keys.add((partition, f"{TARGET_TYPE_PREFIX}{validated.event.target.type}"))
        for key in sorted(keys - self._remembered):
            self._put_new(key)
            if len(self._remembered) >= MAX_REMEMBERED:
                self._remembered.clear()
            self._remembered.add(key)

    def _put_new(self, key: FacetKey) -> None:
        """Write one value unless it is already recorded.

        Args:
            key: Its partition and sort key.
        """
        try:
            self._repo.put(facet_item(key), condition=Attr("PK").not_exists())
        except ConditionFailed:
            return


class FacetListing:
    """Lists the actions and target types an organization has recorded."""

    def __init__(self, repository: Repository, keyring: SealingKeyring) -> None:
        """Bind the listing to the event table and the tenant keyring.

        Args:
            repository: The repository over the event table.
            keyring: Tells whether the tenant was shredded.
        """
        self._repo = repository
        self._keyring = keyring

    def read(self, tenant_id: str, organization_id: str, *, limit: int = MAX_VALUES) -> Facets:
        """Read an organization's recorded values.

        Args:
            tenant_id: The tenant, taken from the caller's key.
            organization_id: The organization.
            limit: The most values in each list.

        Returns:
            The values, both lists empty for an organization the tenant has no events for.

        Raises:
            OrgShredded: When the tenant was shredded.
        """
        try:
            self._keyring.require_live(tenant_id)
        except OrgShredded:
            raise
        except OrgKeyMissing:
            return Facets(actions=[], target_types=[], truncated=False)
        partition = facet_pk(tenant_id, organization_id)
        actions = self._values(partition, ACTION_PREFIX, limit + 1)
        target_types = self._values(partition, TARGET_TYPE_PREFIX, limit + 1)
        return Facets(
            actions=actions[:limit],
            target_types=target_types[:limit],
            truncated=len(actions) > limit or len(target_types) > limit,
        )

    def _values(self, partition: str, prefix: str, limit: int) -> list[str]:
        """Read one kind of value.

        Args:
            partition: The organization's partition.
            prefix: The kind's sort-key prefix.
            limit: The most values to read.

        Returns:
            The values, in alphabetical order.
        """
        page = self._repo.query(Key("PK").eq(partition) & Key("SK").begins_with(prefix), limit=limit)
        return [str(item["SK"]).removeprefix(prefix) for item in page.items]


@lru_cache(maxsize=1)
def remembered_facets() -> set[FacetKey]:
    """Return the process-wide memory of recorded values, so it spans requests.

    Returns:
        The cached set.
    """
    return set()


def reset_remembered_facets() -> None:
    """Forget every recorded value, for tests that start from an empty table."""
    remembered_facets.cache_clear()
