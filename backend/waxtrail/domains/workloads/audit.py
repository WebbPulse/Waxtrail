"""Record every workload identity registered or removed as an event in the tenant's own stream.

The events sit beside the API key lifecycle events and take the same path a tenant's own
events do, so they are chained, sealed and checkpointed like any other.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID, AuditEventRejectedError
from waxtrail.domains.events.schema import ValidatedEvent, validate_event
from waxtrail.domains.workloads.store import AwsRole

if TYPE_CHECKING:
    from datetime import datetime

    from pydantic import JsonValue

    from waxtrail.domains.events.store import EventStore, WriteResult
    from waxtrail.domains.workloads.store import WorkloadIdentity

type IdentityChange = Literal["created", "removed"]
"""What happened to an identity."""

TARGET_TYPE: Final = "workload_identity"
"""The target type of identity events, and the last part of their action namespace."""


def record_identity_event(
    store: EventStore, identity: WorkloadIdentity, change: IdentityChange, *, actor_id: str, occurred_at: datetime
) -> WriteResult:
    """Append the audit event for one identity change to its tenant's stream.

    Args:
        store: The event store.
        identity: The identity about to change.
        change: What is about to happen to it.
        actor_id: The id of the API key making the change.
        occurred_at: When the change was made.

    Returns:
        The append outcome: `created`, `duplicate` on a retry, or `stream_busy`.

    Raises:
        AuditEventRejectedError: When the built event does not pass wire v1 validation.
    """
    payload: dict[str, JsonValue] = {"scopes": list(identity.scopes)}
    if isinstance(identity.trust, AwsRole):
        payload["role_arn"] = identity.trust.role_arn
    else:
        trust = identity.trust.trust
        payload |= {"issuer": trust.issuer, "audience": trust.audience, "subject": trust.subject}
        payload["claims"] = dict(identity.trust.claims)
    raw: dict[str, JsonValue] = {
        "idempotency_key": f"{TARGET_TYPE}.{change}:{identity.identity_id}",
        "organization_id": SYSTEM_ORGANIZATION_ID,
        "action": f"waxtrail.{TARGET_TYPE}.{change}",
        "occurred_at": occurred_at.isoformat(),
        "actor": {"id": actor_id, "kind": "api_key", "credential": {"id": actor_id, "kind": "api_key"}},
        "target": {"type": TARGET_TYPE, "id": identity.identity_id, "label": identity.name},
        "payload": payload,
    }
    validated = validate_event(raw, received_at=occurred_at)
    if not isinstance(validated, ValidatedEvent):
        message = f"The {change} event for workload identity {identity.identity_id} failed validation: {validated}"
        raise AuditEventRejectedError(message)
    return store.append_batch(identity.tenant_id, [(0, validated)], received_at=occurred_at)[0]
