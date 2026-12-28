"""Register and remove workload identities, each recorded in the tenant's stream first.

A removal goes ahead unrecorded only when the tenant's encryption key can never seal the
event, as an API key's revocation does: a workload must always be removable.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from fastapi import HTTPException, status
from webbpulse.messages import unauthenticated
from webbpulse.metrics import emit
from webbpulse.tenancy import OrgShredded

from waxtrail.domains.workloads.audit import record_identity_event
from waxtrail.domains.workloads.store import KeyClosedError
from waxtrail.metrics import METRIC_NAMESPACE, UNRECORDED_METRIC
from waxtrail.sealing import UnreadableTenantKeyError
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from waxtrail.domains.events.store import EventStore, WriteResult
    from waxtrail.domains.workloads.store import WorkloadIdentity, WorkloadStore

_LOG: Final = logging.getLogger(__name__)

STREAM_BUSY_RETRY_SECONDS: Final = 1
"""The `Retry-After` sent when the tenant's audit stream was too contended to record a change."""


def _require_recorded(result: WriteResult) -> None:
    """Abort a change whose audit event was not stored.

    Args:
        result: The append outcome.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy.
    """
    if result.status == "stream_busy":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The change could not be recorded in the audit stream. Retry it.",
            headers={"Retry-After": str(STREAM_BUSY_RETRY_SECONDS)},
        )


def _closed() -> HTTPException:
    """Build the refusal of a key that is being revoked.

    Returns:
        The same 401 a revoked key gets.
    """
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=unauthenticated(),
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_open(workloads: WorkloadStore, tenant_id: str, key_id: str) -> None:
    """Refuse to create anything with an API key that is being revoked.

    Args:
        workloads: The store holding the closed keys' marks.
        tenant_id: The tenant.
        key_id: The id of the key asking.

    Raises:
        HTTPException: 401 when the key's revocation has begun.
    """
    if workloads.is_closed(tenant_id, key_id):
        raise _closed()


def register(workloads: WorkloadStore, events: EventStore, identity: WorkloadIdentity) -> None:
    """Record and then store a new identity, unless the key asking is being revoked.

    A key closed between the two leaves a recorded creation with no identity, so the removal
    is recorded as well.

    Args:
        workloads: The identity store.
        events: The event store.
        identity: The identity.

    Raises:
        HTTPException: 401 when the key is being revoked, or 503 with `Retry-After` when the
            tenant's stream was too busy.
        OrgShredded: When the tenant's keys were destroyed, so nothing can be recorded.
    """
    require_open(workloads, identity.tenant_id, identity.created_by)
    _require_recorded(
        record_identity_event(events, identity, "created", actor_id=identity.created_by, occurred_at=datetime.now(UTC))
    )
    try:
        workloads.add(identity)
    except KeyClosedError as error:
        remove(workloads, events, identity, actor_id=identity.created_by)
        raise _closed() from error


def remove(workloads: WorkloadStore, events: EventStore, identity: WorkloadIdentity, *, actor_id: str) -> None:
    """Record and then make an identity's removal, which ends its tokens at once.

    Args:
        workloads: The identity store.
        events: The event store.
        identity: The live identity.
        actor_id: The id of the API key asking.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy, which
            leaves the identity in place so the removal can be retried.
    """
    now = datetime.now(UTC)
    try:
        _require_recorded(record_identity_event(events, identity, "removed", actor_id=actor_id, occurred_at=now))
    except (OrgShredded, UnreadableTenantKeyError) as error:
        _LOG.exception(
            "Removing workload identity %s, asked by %s, without an audit event: %s",
            identity.identity_id,
            actor_id,
            type(error).__name__,
        )
        emit(
            namespace=METRIC_NAMESPACE,
            metrics={UNRECORDED_METRIC: 1},
            dimensions={"Environment": get_settings().environment},
            properties={
                "tenant_id": identity.tenant_id,
                "identity_id": identity.identity_id,
                "reason": type(error).__name__,
            },
        )
    workloads.remove(identity, now)
