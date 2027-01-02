"""The webhook destinations a tenant's events are sent to.

A destination lives in the event table, which the API may add to but never update or delete
from, under PK `T#<tenant>` and SK `H#<destination_id>`. Its address and signing secret are
sealed together under the tenant's key and bound to that row, so they go with the key when
the tenant is shredded. Only the address's host is kept in the clear, for the audit trail.

A destination id carries its tenant's id, so reading one can never land in another tenant.
Removing a destination replaces it with a mark that DynamoDB expires and that holds no
address or secret. Like a workload identity, a destination is stored only in a transaction
that finds the API key creating it still open.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed, TransactionCanceled, retry_transaction

from waxtrail.db import TTL_ATTRIBUTE
from waxtrail.domains.events.organizations import TENANT_PREFIX
from waxtrail.domains.workloads.store import KeyClosedError, closed_key

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from datetime import datetime

    from webbpulse.dynamodb import Item, Repository

    from waxtrail.sealing import SealingKeyring

DESTINATION_PREFIX: Final = "H#"
"""The sort-key prefix of a webhook destination in its tenant's partition."""

SECRET_PREFIX: Final = "whsec_"  # noqa: S105
"""What every signing secret starts with, so one is recognised where it should not be."""

ENDPOINT_PURPOSE: Final = "webhook_endpoint"
"""The purpose an address and its signing secret are sealed with."""

REMOVED_RETENTION: Final = timedelta(days=30)
"""How long a removed destination's mark is kept before DynamoDB expires it."""

_REMOVED_AT: Final = "removed_at"

_SEALED: Final = "sealed"

_DESTINATION_ID: Final = re.compile(r"^whd_[0-9A-HJKMNP-TV-Z]{26}_[0-9a-f]{32}$")


@dataclass(frozen=True, slots=True)
class Endpoint:
    """What a destination keeps sealed.

    Attributes:
        url: The address events are sent to.
        secret: The secret every delivery is signed with.
    """

    url: str = field(repr=False)
    secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WebhookDestination:
    """An address a tenant has every one of its events sent to.

    Attributes:
        destination_id: The destination's id.
        tenant_id: The tenant it belongs to.
        name: The label its tenant knows it by.
        host: The host of its address.
        sealed: Its address and signing secret, sealed under the tenant's key.
        created_at: When it was created.
        created_by: The id of the API key that created it.
    """

    destination_id: str
    tenant_id: str
    name: str
    host: str
    sealed: str = field(repr=False)
    created_at: str
    created_by: str


def new_destination_id(tenant_id: str) -> str:
    """Allocate a destination id.

    Args:
        tenant_id: The tenant the destination will belong to.

    Returns:
        The id.
    """
    return f"whd_{tenant_id}_{secrets.token_hex(16)}"


def new_secret() -> str:
    """Make a signing secret from 32 random bytes.

    Returns:
        The secret.
    """
    return f"{SECRET_PREFIX}{secrets.token_urlsafe(32)}"


def seal_endpoint(keyring: SealingKeyring, tenant_id: str, destination_id: str, endpoint: Endpoint) -> str:
    """Seal an address and its secret to the destination they belong to.

    Args:
        keyring: The tenant keyring.
        tenant_id: The tenant.
        destination_id: The destination.
        endpoint: The address and secret.

    Returns:
        The sealed value.

    Raises:
        OrgShredded: When the tenant was shredded.
    """
    plaintext = json.dumps({"url": endpoint.url, "secret": endpoint.secret}).encode()
    return keyring.encrypt(
        tenant_id, plaintext, purpose=ENDPOINT_PURPOSE, bindings=_bindings(destination_id), create=False
    )


def open_endpoints(
    keyring: SealingKeyring, tenant_id: str, destinations: Sequence[WebhookDestination]
) -> list[Endpoint]:
    """Open the addresses and secrets of some of a tenant's destinations.

    Args:
        keyring: The tenant keyring.
        tenant_id: The tenant asking, never read from what is stored.
        destinations: The destinations.

    Returns:
        Each destination's address and secret, in the order given.

    Raises:
        OrgShredded: When the tenant was shredded.
        EnvelopeOpenFailed: When a sealed value was moved or changed.
    """
    if not destinations:
        return []
    open_one = keyring.opener(tenant_id, purpose=ENDPOINT_PURPOSE)
    return [_endpoint(open_one, destination) for destination in destinations]


class DestinationStore:
    """Reads and writes webhook destinations."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the event table.

        Args:
            repository: The repository over the event table.
        """
        self._repo = repository

    def add(self, destination: WebhookDestination) -> None:
        """Store a destination, unless the API key creating it is being revoked.

        Args:
            destination: The destination, with a fresh id.

        Raises:
            KeyClosedError: The key was closed first, so nothing was stored.
            TransactionCanceled: The write kept losing to contention, so nothing was stored.
        """
        absent = Attr("PK").not_exists()
        actions = [
            self._repo.put_action(_item(destination), condition=absent),
            self._repo.condition_check(closed_key(destination.tenant_id, destination.created_by), condition=absent),
        ]
        try:
            retry_transaction(lambda: self._repo.transact_write(actions))
        except TransactionCanceled as cancelled:
            if cancelled.conditional_check_failed:
                raise KeyClosedError from cancelled
            raise

    def find(self, tenant_id: str, destination_id: str) -> WebhookDestination | None:
        """Read one of a tenant's live destinations.

        Args:
            tenant_id: The tenant.
            destination_id: The id, as a caller sent it.

        Returns:
            The destination, or None when the tenant has none by that id or it was removed.
        """
        if _DESTINATION_ID.fullmatch(destination_id) is None or _tenant_of(destination_id) != tenant_id:
            return None
        item = self._repo.get(_key(destination_id), consistent=True)
        return None if item is None or _REMOVED_AT in item else _destination(item)

    def live(self, tenant_id: str) -> list[WebhookDestination]:
        """List a tenant's live destinations.

        Args:
            tenant_id: The tenant.

        Returns:
            The destinations, oldest first.
        """
        items = self._repo.iter_query(
            Key("PK").eq(f"{TENANT_PREFIX}{tenant_id}") & Key("SK").begins_with(DESTINATION_PREFIX), consistent=True
        )
        destinations = [_destination(item) for item in items if _REMOVED_AT not in item]
        return sorted(destinations, key=lambda destination: (destination.created_at, destination.destination_id))

    def created_by(self, tenant_id: str, key_ids: Collection[str]) -> list[WebhookDestination]:
        """List the live destinations some API keys created.

        Args:
            tenant_id: The tenant.
            key_ids: The ids of the keys.

        Returns:
            The destinations, oldest first.
        """
        return [destination for destination in self.live(tenant_id) if destination.created_by in key_ids]

    def reseal(self, destination: WebhookDestination, sealed: str) -> bool:
        """Replace a destination's sealed address and secret.

        Args:
            destination: The destination, as it was read.
            sealed: The new sealed value.

        Returns:
            True when it was replaced, False when it was removed or changed since it was read.
        """
        return self._replace(_item(replace(destination, sealed=sealed)), destination)

    def remove(self, destination: WebhookDestination, now: datetime) -> bool:
        """Replace a destination with its removal mark, which stops every delivery to it.

        Args:
            destination: The destination.
            now: When it was removed.

        Returns:
            True when this call removed it, False when it was already gone.
        """
        mark = {name: value for name, value in _item(destination).items() if name != _SEALED}
        mark |= {_REMOVED_AT: now.isoformat(), TTL_ATTRIBUTE: int((now + REMOVED_RETENTION).timestamp())}
        return self._replace(mark, None)

    def _replace(self, item: Item, expected: WebhookDestination | None) -> bool:
        """Write over a live destination.

        Args:
            item: What to store.
            expected: The destination it must still be, or None for any live one.

        Returns:
            True when it was written.
        """
        condition = Attr("PK").exists() & Attr(_REMOVED_AT).not_exists()
        if expected is not None:
            condition &= Attr(_SEALED).eq(expected.sealed)
        try:
            self._repo.put(item, condition=condition)
        except ConditionFailed:
            return False
        return True


def _tenant_of(destination_id: str) -> str:
    """Read the tenant out of a destination id.

    Args:
        destination_id: A well-formed destination id.

    Returns:
        The tenant id.
    """
    return destination_id.split("_")[1]


def _key(destination_id: str) -> dict[str, str]:
    """Build a destination's key from its id.

    Args:
        destination_id: A well-formed destination id.

    Returns:
        The primary key.
    """
    return {"PK": f"{TENANT_PREFIX}{_tenant_of(destination_id)}", "SK": f"{DESTINATION_PREFIX}{destination_id}"}


def _bindings(destination_id: str) -> dict[str, str]:
    """Build what a sealed endpoint is bound to.

    Args:
        destination_id: A well-formed destination id.

    Returns:
        The row it is stored in.
    """
    key = _key(destination_id)
    return {"pk": key["PK"], "sk": key["SK"]}


def _endpoint(open_one: Callable[[str, Mapping[str, str]], bytes], destination: WebhookDestination) -> Endpoint:
    """Open one destination's address and secret.

    Args:
        open_one: The tenant's opener.
        destination: The destination.

    Returns:
        The address and secret.
    """
    opened = json.loads(open_one(destination.sealed, _bindings(destination.destination_id)))
    return Endpoint(url=str(opened["url"]), secret=str(opened["secret"]))


def _item(destination: WebhookDestination) -> Item:
    """Build the item that stores a destination.

    Args:
        destination: The destination.

    Returns:
        The item.
    """
    return {
        **_key(destination.destination_id),
        "destination_id": destination.destination_id,
        "tenant_id": destination.tenant_id,
        "name": destination.name,
        "host": destination.host,
        _SEALED: destination.sealed,
        "created_at": destination.created_at,
        "created_by": destination.created_by,
    }


def _destination(item: Item) -> WebhookDestination:
    """Read a destination from its item.

    Args:
        item: The stored item.

    Returns:
        The destination.
    """
    return WebhookDestination(
        destination_id=str(item["destination_id"]),
        tenant_id=str(item["tenant_id"]),
        name=str(item["name"]),
        host=str(item["host"]),
        sealed=str(item[_SEALED]),
        created_at=str(item["created_at"]),
        created_by=str(item["created_by"]),
    )
