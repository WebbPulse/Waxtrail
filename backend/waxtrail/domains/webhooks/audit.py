"""Record every change to a webhook destination as an event in the tenant's own stream.

The event names the address's host and nothing more of it: a path or a query string can hold
a credential, and anyone holding `events:read` can read the event.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID, AuditEventRejectedError, credential_actor
from waxtrail.domains.events.schema import ValidatedEvent, validate_event

if TYPE_CHECKING:
    from datetime import datetime

    from pydantic import JsonValue

    from waxtrail.domains.events.store import EventStore, WriteResult
    from waxtrail.domains.webhooks.store import WebhookDestination

type DestinationChange = Literal["created", "secret_rotated", "removed"]
"""What happened to a destination."""

TARGET_TYPE: Final = "webhook_destination"
"""The target type of destination events, and the middle part of their actions."""


def record_destination_event(
    store: EventStore,
    destination: WebhookDestination,
    change: DestinationChange,
    *,
    actor_id: str,
    occurred_at: datetime,
) -> WriteResult:
    """Append the audit event for one destination change to its tenant's stream.

    Args:
        store: The event store.
        destination: The destination about to change.
        change: What is about to happen to it.
        actor_id: The id of the API key making the change.
        occurred_at: When the change was made.

    Returns:
        The append outcome: `created`, `duplicate` on a retry, or `stream_busy`.

    Raises:
        AuditEventRejectedError: When the built event does not pass wire v1 validation.
    """
    once = f"{TARGET_TYPE}.{change}:{destination.destination_id}"
    rotation = f"{once}:{int(occurred_at.timestamp() * 1_000_000)}"
    raw: dict[str, JsonValue] = {
        "idempotency_key": rotation if change == "secret_rotated" else once,
        "organization_id": SYSTEM_ORGANIZATION_ID,
        "action": f"waxtrail.{TARGET_TYPE}.{change}",
        "occurred_at": occurred_at.isoformat(),
        "actor": credential_actor(actor_id),
        "target": {"type": TARGET_TYPE, "id": destination.destination_id, "label": destination.name},
        "payload": {"host": destination.host},
    }
    validated = validate_event(raw, received_at=occurred_at)
    if not isinstance(validated, ValidatedEvent):
        message = (
            f"The {change} event for webhook destination {destination.destination_id} failed validation: {validated}"
        )
        raise AuditEventRejectedError(message)
    return store.append_batch(destination.tenant_id, [(0, validated)], received_at=occurred_at)[0]
