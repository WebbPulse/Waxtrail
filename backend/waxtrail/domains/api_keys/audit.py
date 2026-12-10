"""Record every API key create and revoke as an audit event in the tenant's own stream.

The event goes through the same validation and `EventStore.append_batch` path a tenant's
own events take, so it is chained, sealed and checkpointed like any other. Its idempotency
key is derived from the action and the key id, so a retried request never records twice.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from waxtrail.domains.events.schema import ValidatedEvent, validate_event

if TYPE_CHECKING:
    from datetime import datetime

    from pydantic import JsonValue
    from webbpulse.identity.api_keys import ApiKeyRecord

    from waxtrail.domains.events.auth import Principal
    from waxtrail.domains.events.store import EventStore, WriteResult

KeyAction = Literal["created", "revoked"]

SYSTEM_ORGANIZATION_ID: Final = "waxtrail"
"""The organization whose stream holds the events Waxtrail itself records for a tenant."""

ACTION_PREFIX: Final = "waxtrail.api_key"
"""The action namespace of key lifecycle events, followed by the `KeyAction`."""

TARGET_TYPE: Final = "api_key"
"""The target type of key lifecycle events."""


class AuditEventRejectedError(RuntimeError):
    """A key lifecycle event failed validation, which means the event builder is wrong."""


def key_event(
    principal: Principal,
    action: KeyAction,
    record: ApiKeyRecord,
    occurred_at: datetime,
) -> ValidatedEvent:
    """Build and validate the audit event for one key create or revoke.

    Args:
        principal: The admin key that made the change.
        action: What happened to the key.
        record: The key that was created or revoked.
        occurred_at: When the change was made.

    Returns:
        The validated event, ready to append.

    Raises:
        AuditEventRejectedError: When the built event does not pass wire v1 validation.
    """
    payload: dict[str, JsonValue] = {"scopes": list(record.scopes), "expires_at": record.expires_at or None}
    raw: dict[str, JsonValue] = {
        "idempotency_key": f"{TARGET_TYPE}.{action}:{record.revoke_handle}",
        "organization_id": SYSTEM_ORGANIZATION_ID,
        "action": f"{ACTION_PREFIX}.{action}",
        "occurred_at": occurred_at.isoformat(),
        "actor": {
            "id": principal.key_id,
            "kind": "api_key",
            "credential": {"id": principal.key_id, "kind": "api_key"},
        },
        "target": {"type": TARGET_TYPE, "id": record.revoke_handle, "label": record.name},
        "payload": payload,
    }
    validated = validate_event(raw, received_at=occurred_at)
    if not isinstance(validated, ValidatedEvent):
        message = f"The {action} event for key {record.revoke_handle} failed validation: {validated}"
        raise AuditEventRejectedError(message)
    return validated


def record_key_event(
    store: EventStore,
    principal: Principal,
    action: KeyAction,
    record: ApiKeyRecord,
    occurred_at: datetime,
) -> WriteResult:
    """Append the audit event for one key create or revoke to the tenant's stream.

    Args:
        store: The event store.
        principal: The admin key that made the change; its tenant owns the stream.
        action: What happened to the key.
        record: The key that was created or revoked.
        occurred_at: When the change was made.

    Returns:
        The append outcome: `created`, `duplicate` on a retry, or `stream_busy`.
    """
    event = key_event(principal, action, record, occurred_at)
    return store.append_batch(principal.tenant_id, [(0, event)], received_at=occurred_at)[0]
