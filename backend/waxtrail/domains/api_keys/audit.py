"""Record every API key create, rotate and revoke as an audit event in the tenant's own stream.

The event goes through the same validation and `EventStore.append_batch` path a tenant's
own events take, so it is chained, sealed and checkpointed like any other. Its idempotency
key is derived from the change and the key id, so a retried request never records twice.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from waxtrail.domains.events.auth import PERSON_PREFIX
from waxtrail.domains.events.schema import ValidatedEvent, validate_event
from waxtrail.domains.workloads.store import is_identity_id

if TYPE_CHECKING:
    from datetime import datetime

    from pydantic import JsonValue
    from webbpulse.identity.api_key_routes import ApiKeyEvent

    from waxtrail.domains.events.store import EventStore, WriteResult

SYSTEM_ORGANIZATION_ID: Final = "waxtrail"
"""The organization whose stream holds the events Waxtrail itself records for a tenant."""

ACTION_PREFIX: Final = "waxtrail.api_key"
"""The action namespace of key lifecycle events, followed by the `ApiKeyChange`."""

TARGET_TYPE: Final = "api_key"
"""The target type of key lifecycle events."""


class AuditEventRejectedError(RuntimeError):
    """A key lifecycle event failed validation, which means the event builder is wrong."""


def credential_actor(credential_id: str) -> dict[str, JsonValue]:
    """Build the actor of an event Waxtrail records about what a credential did.

    Args:
        credential_id: The caller's `key_id`: an API key's or workload identity's id, or a
            person's user id behind `user:`.

    Returns:
        The actor. A machine's kind and credential kind say which of the two it is; a person
        is named by user id alone, never by email address.
    """
    if credential_id.startswith(PERSON_PREFIX):
        return {"id": credential_id.removeprefix(PERSON_PREFIX), "kind": "user"}
    kind = "workload_identity" if is_identity_id(credential_id) else "api_key"
    return {"id": credential_id, "kind": kind, "credential": {"id": credential_id, "kind": kind}}


def key_event(change: ApiKeyEvent, occurred_at: datetime) -> ValidatedEvent:
    """Build and validate the audit event for one key change.

    Args:
        change: The change the shared API key router is about to make.
        occurred_at: When the change was made.

    Returns:
        The validated event, ready to append.

    Raises:
        AuditEventRejectedError: When the built event does not pass wire v1 validation.
    """
    record = change.record
    actor_id = change.principal.created_by or change.principal.user_id
    payload: dict[str, JsonValue] = {"scopes": list(record.scopes), "expires_at": record.expires_at or None}
    if change.previous is not None:
        payload["replaces"] = change.previous.revoke_handle
        payload["grace_seconds"] = change.grace_seconds
    raw: dict[str, JsonValue] = {
        "idempotency_key": f"{TARGET_TYPE}.{change.change}:{record.revoke_handle}",
        "organization_id": SYSTEM_ORGANIZATION_ID,
        "action": f"{ACTION_PREFIX}.{change.change}",
        "occurred_at": occurred_at.isoformat(),
        "actor": credential_actor(actor_id),
        "target": {"type": TARGET_TYPE, "id": record.revoke_handle, "label": record.name},
        "payload": payload,
    }
    validated = validate_event(raw, received_at=occurred_at)
    if not isinstance(validated, ValidatedEvent):
        message = f"The {change.change} event for key {record.revoke_handle} failed validation: {validated}"
        raise AuditEventRejectedError(message)
    return validated


def record_key_event(store: EventStore, change: ApiKeyEvent, occurred_at: datetime) -> WriteResult:
    """Append the audit event for one key change to the tenant's stream.

    Args:
        store: The event store.
        change: The change the shared API key router is about to make; its tenant owns the stream.
        occurred_at: When the change was made.

    Returns:
        The append outcome: `created`, `duplicate` on a retry, or `stream_busy`.
    """
    event = key_event(change, occurred_at)
    return store.append_batch(change.tenant_id, [(0, event)], received_at=occurred_at)[0]
