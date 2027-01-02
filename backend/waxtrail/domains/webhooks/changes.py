"""Create, re-sign and remove webhook destinations, each recorded in the tenant's stream first.

A removal goes ahead unrecorded only when the tenant's encryption key can never seal the
event, as an API key's revocation does: a tenant must always be able to stop its events
being sent somewhere.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Final

from fastapi import Depends
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.events.auth import workload_store
from waxtrail.domains.events.router import event_store
from waxtrail.domains.events.store import EventStore  # noqa: TC001
from waxtrail.domains.webhooks.audit import record_destination_event
from waxtrail.domains.webhooks.store import (
    DestinationStore,
    Endpoint,
    WebhookDestination,
    new_destination_id,
    new_secret,
    open_endpoints,
    seal_endpoint,
)
from waxtrail.domains.workloads.changes import key_closed, require_open, require_recorded
from waxtrail.domains.workloads.store import KeyClosedError, WorkloadStore
from waxtrail.metrics import emit_unrecorded
from waxtrail.sealing import SealingKeyring, UnreadableTenantKeyError, get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from waxtrail.domains.events.auth import Principal

_LOG: Final = logging.getLogger(__name__)


class DestinationChangedError(Exception):
    """The destination was removed or given another secret while this change was made."""


def destination_store() -> DestinationStore:
    """Return the store of webhook destinations, a dependency tests can override.

    Returns:
        The store over the event table.
    """
    return DestinationStore(repository(get_settings()))


@dataclass(frozen=True, slots=True)
class DestinationChanges:
    """Makes changes to webhook destinations.

    Attributes:
        destinations: The destination store.
        workloads: The store holding the marks of API keys being revoked.
        events: The event store each change is recorded in.
        keyring: The tenant keyring.
    """

    destinations: DestinationStore
    workloads: WorkloadStore
    events: EventStore
    keyring: SealingKeyring

    def create(self, principal: Principal, *, name: str, url: str, host: str) -> tuple[WebhookDestination, Endpoint]:
        """Record and then store a new destination, unless the key asking is being revoked.

        A key closed between the two leaves a recorded creation with no destination, so the
        removal is recorded as well.

        Args:
            principal: The API key asking.
            name: The destination's label.
            url: The address, already checked.
            host: The address's host.

        Returns:
            The destination, with its address and new signing secret.

        Raises:
            HTTPException: 401 when the key is being revoked, or 503 with `Retry-After` when the
                tenant's stream was too busy.
            OrgShredded: When the tenant's keys were destroyed.
        """
        require_open(self.workloads, principal.tenant_id, principal.key_id)
        now = datetime.now(UTC)
        destination = WebhookDestination(
            destination_id=new_destination_id(principal.tenant_id),
            tenant_id=principal.tenant_id,
            name=name,
            host=host,
            sealed="",
            created_at=now.isoformat(),
            created_by=principal.key_id,
        )
        require_recorded(
            record_destination_event(self.events, destination, "created", actor_id=principal.key_id, occurred_at=now)
        )
        endpoint = Endpoint(url=url, secret=new_secret())
        sealed = seal_endpoint(self.keyring, principal.tenant_id, destination.destination_id, endpoint)
        destination = replace(destination, sealed=sealed)
        try:
            self.destinations.add(destination)
        except KeyClosedError as error:
            self.remove(destination, actor_id=principal.key_id)
            raise key_closed() from error
        return destination, endpoint

    def rotate_secret(self, destination: WebhookDestination, *, actor_id: str) -> Endpoint:
        """Record and then make a destination's change to a new signing secret.

        Args:
            destination: The live destination.
            actor_id: The id of the API key asking.

        Returns:
            The same address with its new secret, which signs every delivery from now on.

        Raises:
            HTTPException: 401 when the key is being revoked, or 503 with `Retry-After` when the
                tenant's stream was too busy.
            DestinationChangedError: When the destination was removed or rotated meanwhile.
            OrgShredded: When the tenant's keys were destroyed.
        """
        require_open(self.workloads, destination.tenant_id, actor_id)
        [current] = open_endpoints(self.keyring, destination.tenant_id, [destination])
        require_recorded(
            record_destination_event(
                self.events, destination, "secret_rotated", actor_id=actor_id, occurred_at=datetime.now(UTC)
            )
        )
        endpoint = Endpoint(url=current.url, secret=new_secret())
        sealed = seal_endpoint(self.keyring, destination.tenant_id, destination.destination_id, endpoint)
        if not self.destinations.reseal(destination, sealed):
            raise DestinationChangedError
        return endpoint

    def remove(self, destination: WebhookDestination, *, actor_id: str) -> None:
        """Record and then make a destination's removal, which stops every delivery to it.

        Args:
            destination: The live destination.
            actor_id: The id of the API key asking.

        Raises:
            HTTPException: 503 with `Retry-After` when the tenant's stream was too busy, which
                leaves the destination in place so the removal can be retried.
        """
        now = datetime.now(UTC)
        try:
            require_recorded(
                record_destination_event(self.events, destination, "removed", actor_id=actor_id, occurred_at=now)
            )
        except (OrgShredded, UnreadableTenantKeyError) as error:
            _LOG.exception(
                "Removing webhook destination %s, asked by %s, without an audit event: %s",
                destination.destination_id,
                actor_id,
                type(error).__name__,
            )
            emit_unrecorded(error, {"tenant_id": destination.tenant_id, "destination_id": destination.destination_id})
        self.destinations.remove(destination, now)


def destination_changes(
    destinations: Annotated[DestinationStore, Depends(destination_store)],
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
    events: Annotated[EventStore, Depends(event_store)],
    keyring: Annotated[SealingKeyring, Depends(get_keyring)],
) -> DestinationChanges:
    """Return what makes changes, a dependency tests can override.

    Args:
        destinations: The destination store.
        workloads: The store holding the marks of API keys being revoked.
        events: The event store.
        keyring: The tenant keyring.

    Returns:
        The changes over those stores.
    """
    return DestinationChanges(destinations, workloads, events, keyring)
