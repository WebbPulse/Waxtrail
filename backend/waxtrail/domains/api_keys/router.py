"""`/v1/api-keys`: the shared `webbpulse.identity.api_key_routes` router, wired to Waxtrail.

The caller is a Waxtrail API key, and the tenant is always that key's own: no route takes a
tenant id. Managing keys needs `org:manage`, the shared tenancy permission the `owner` and
`admin` roles hold, and a minted key may carry only scopes its minter already holds. Each
create, rotate and revoke is first recorded as an audit event in the tenant's stream, and the
key is written or revoked only once that event is stored. Revoking a key also revokes every
live key it minted and removes the workload identities they registered, so a leaked admin key
leaves no way in behind.

A revocation is the one change that goes ahead unrecorded, and only when the tenant's
encryption key can never seal the event: a leaked key must always be revocable. The missing
event is logged as an error and counted in `KeyRevocationUnrecorded`, which has an alarm.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, status
from starlette.concurrency import run_in_threadpool
from webbpulse.identity.api_key_routes import ApiKeyPrincipal
from webbpulse.identity.api_key_routes import router as api_key_router
from webbpulse.metrics import emit
from webbpulse.tenancy import OrgShredded

from waxtrail.domains.api_keys.audit import record_key_event
from waxtrail.domains.api_keys.lineage import descended_from, minted_by
from waxtrail.domains.events.auth import Principal, api_key_store, authenticate, workload_store
from waxtrail.domains.events.router import event_store
from waxtrail.domains.workloads.changes import remove
from waxtrail.metrics import METRIC_NAMESPACE, UNRECORDED_METRIC
from waxtrail.sealing import UnreadableTenantKeyError
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webbpulse.identity.api_key_routes import ApiKeyEvent
    from webbpulse.identity.api_keys import ApiKeyRecord

_LOG: Final = logging.getLogger(__name__)

GRANTABLE_SCOPES: Final = frozenset({"events:read", "events:write", "org:manage"})
"""The scopes a key minted here may carry."""

KEY_KIND: Final = "service"
"""The `webbpulse.identity.api_keys` kind of every key minted here: a machine, not a person."""

ROUTE_PREFIX: Final = "/v1"
"""Where the shared router's `/api-keys` collection is mounted."""

STREAM_BUSY_RETRY_SECONDS: Final = 1
"""The `Retry-After` sent when the tenant's audit stream was too contended to record a change."""


def key_manager(caller: Annotated[Principal, Depends(authenticate)]) -> ApiKeyPrincipal:
    """Resolve the bearer key to the principal the shared router manages keys as.

    The key's scopes double as its permissions, so a key carrying `org:manage` passes the
    shared router's default permission check.

    Args:
        caller: The authenticated Waxtrail API key.

    Returns:
        A service principal in the key's tenant, recording the key as the creator.
    """
    return ApiKeyPrincipal(
        tenant_id=caller.tenant_id,
        user_id=f"{KEY_KIND}:{caller.tenant_id}",
        permissions=caller.scopes,
        scopes=caller.scopes,
        kind=KEY_KIND,
        created_by=caller.key_id,
    )


async def append_change(change: ApiKeyEvent) -> None:
    """Append a key change to the tenant's audit stream.

    Args:
        change: The change about to be made.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy, which
            aborts the change.
    """
    result = await run_in_threadpool(record_key_event, event_store(), change, datetime.now(UTC))
    if result.status == "stream_busy":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The change could not be recorded in the audit stream. Retry it.",
            headers={"Retry-After": str(STREAM_BUSY_RETRY_SECONDS)},
        )


async def append_revocation(change: ApiKeyEvent) -> None:
    """Append a revocation to the tenant's audit stream, or report that it can never be recorded.

    Args:
        change: The revocation about to be made.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy, which
            aborts the revocation so it can be retried and recorded.
    """
    try:
        await append_change(change)
    except (OrgShredded, UnreadableTenantKeyError) as error:
        _LOG.exception(
            "Revoking key %s of tenant %s, asked by %s, without an audit event: %s",
            change.record.revoke_handle,
            change.tenant_id,
            change.principal.created_by,
            type(error).__name__,
        )
        emit(
            namespace=METRIC_NAMESPACE,
            metrics={UNRECORDED_METRIC: 1},
            dimensions={"Environment": get_settings().environment},
            properties={
                "tenant_id": change.tenant_id,
                "key_id": change.record.revoke_handle,
                "reason": type(error).__name__,
            },
        )


async def remove_identities(change: ApiKeyEvent, keys: Sequence[ApiKeyRecord]) -> None:
    """Remove the workload identities a revoked key and its descendants registered.

    Expired descendants count too: an identity outlives the key that registered it.

    Args:
        change: The revocation about to be made.
        keys: Every key of the tenant.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy.
    """
    caller_id = change.principal.created_by
    key_ids = {record.revoke_handle for record in descended_from(change.record, keys, caller_id=caller_id)}
    key_ids.add(change.record.revoke_handle)
    workloads = workload_store()
    for identity in await run_in_threadpool(workloads.registered_by, change.tenant_id, key_ids):
        await run_in_threadpool(
            partial(remove, workloads, event_store(), identity, actor_id=caller_id or change.principal.user_id)
        )


async def record_change(change: ApiKeyEvent) -> None:
    """Record a key change before the shared router makes it, revoking a revoked key's descendants first.

    Each descendant is recorded and then revoked before the key itself, so a request aborted
    part way can be retried and picks up where it stopped.

    Args:
        change: The change about to be made.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy.
    """
    if change.change == "revoked":
        store = api_key_store()
        keys = await run_in_threadpool(store.list_for_tenant, change.tenant_id)
        await remove_identities(change, keys)
        for minted in minted_by(change.record, keys, caller_id=change.principal.created_by, now=datetime.now(UTC)):
            await append_revocation(replace(change, record=minted))
            await run_in_threadpool(store.revoke, minted.key_hash)
        await append_revocation(change)
        return
    await append_change(change)


def build_router() -> APIRouter:
    """Build the API key routes over the configured `api-keys` table.

    Returns:
        The shared router, mounted under `/v1` and tagged `api-keys`.
    """
    mounted = APIRouter(prefix=ROUTE_PREFIX, tags=["api-keys"])
    mounted.include_router(
        api_key_router(
            store=api_key_store(),
            principal=key_manager,
            scopes=GRANTABLE_SCOPES,
            before_change=record_change,
        )
    )
    return mounted
