"""`/v1/api-keys`: the shared `webbpulse.identity.api_key_routes` router, wired to Waxtrail.

The caller is a Waxtrail API key, and the tenant is always that key's own: no route takes a
tenant id. Managing keys needs `org:manage`, the shared tenancy permission the `owner` and
`admin` roles hold, and a minted key may carry only scopes its minter already holds. Each
create, rotate and revoke is first recorded as an audit event in the tenant's stream, and the
key is written or revoked only once that event is stored.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, status
from starlette.concurrency import run_in_threadpool
from webbpulse.identity.api_key_routes import ApiKeyPrincipal
from webbpulse.identity.api_key_routes import router as api_key_router

from waxtrail.domains.api_keys.audit import record_key_event
from waxtrail.domains.events.auth import Principal, api_key_store, authenticate
from waxtrail.domains.events.router import event_store

if TYPE_CHECKING:
    from webbpulse.identity.api_key_routes import ApiKeyEvent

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


async def record_change(change: ApiKeyEvent) -> None:
    """Append a key change to the tenant's audit stream before the shared router makes it.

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
