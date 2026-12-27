"""Where the deployed isolation suite's two test tenants live, shared with their provisioning script."""

from __future__ import annotations

from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, TypedDict

if TYPE_CHECKING:
    from webbpulse.e2e.client import E2EClient

STAGING_SSM_PREFIX: Final = "/waxtrail-staging/e2e-isolation"
"""The SSM path holding staging's test tenant credentials."""

TENANT_PARAMETERS: Final = ("tenant-c", "tenant-d")
"""The parameter names under the prefix, one per test tenant.

`tenant-a` and `tenant-b` are retired: their keys predate the shared keyring's format (AUDIT-97).
"""

READER_PARAMETER: Final = "tenant-c-reader"
"""The parameter holding a second key of `tenant-c`, which can only read events.

The browser cases sign in with it, so no key that can write or manage keys enters a browser.
"""

ORGANIZATION_ID: Final = "isolation-e2e"
"""The organization both test tenants record their seed events under."""

SHARED_ACTION: Final = "isolation.seeded"
"""The action tenants provisioned before AUDIT-103 all recorded, which therefore proves no leak."""

STORED_STATUSES: Final = frozenset({"created", "duplicate"})
"""What the API answers for a seed event that is in the trail, just now or from an overlapping run."""


class SeedParty(TypedDict):
    """Who acted in a seed event."""

    id: str


class SeedTarget(TypedDict):
    """What a seed event acted on."""

    type: str
    id: str


class SeedEvent(TypedDict):
    """An event whose action and target type name the tenant that records it."""

    organization_id: str
    action: str
    occurred_at: str
    actor: SeedParty
    target: SeedTarget
    idempotency_key: str


def own_action(tenant_id: str) -> str:
    """Name the action only this tenant records.

    Args:
        tenant_id: The tenant.

    Returns:
        The action.
    """
    return f"isolation.seeded_{tenant_id.lower()}"


def own_target_type(tenant_id: str) -> str:
    """Name the target type only this tenant records.

    Args:
        tenant_id: The tenant.

    Returns:
        The target type.
    """
    return f"tenant_{tenant_id.lower()}"


def seed_event(tenant_id: str) -> SeedEvent:
    """Build the event that gives a tenant facets no other tenant has.

    Its idempotency key is the same every time, so runs that overlap store it once.

    Args:
        tenant_id: The tenant.

    Returns:
        The event, ready to send.
    """
    return {
        "organization_id": ORGANIZATION_ID,
        "action": own_action(tenant_id),
        "occurred_at": datetime.now(UTC).isoformat(),
        "actor": {"id": ORGANIZATION_ID},
        "target": {"type": own_target_type(tenant_id), "id": ORGANIZATION_ID},
        "idempotency_key": own_action(tenant_id),
    }


def record_own_values_once(client: E2EClient, tenant_id: str) -> bool:
    """Record a tenant's seed event unless its facets already hold it.

    Events can never be deleted, so a tenant that has its own action is never written to again.

    Args:
        client: Sends requests as the tenant.
        tenant_id: The tenant.

    Returns:
        True when the event was recorded now.

    Raises:
        RuntimeError: When the API refused the read or did not store the event.
    """
    facets = client.get("/v1/facets", params={"organization_id": ORGANIZATION_ID})
    if facets.status_code != HTTPStatus.OK:
        message = f"The seed check failed: the facets answered {facets.status_code}"
        raise RuntimeError(message)
    if own_action(tenant_id) in facets.json()["actions"]:
        return False
    response = client.post("/v1/events", json={"events": [seed_event(tenant_id)]})
    if response.status_code != HTTPStatus.OK or response.json()["results"][0]["status"] not in STORED_STATUSES:
        message = f"The seed event was not stored: the API answered {response.status_code}"
        raise RuntimeError(message)
    return True
