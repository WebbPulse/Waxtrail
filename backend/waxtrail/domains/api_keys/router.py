"""`/v1/api-keys`: a tenant admin mints, lists and revokes its own tenant's API keys.

The caller is an API key carrying `org:manage`, the shared tenancy permission the `owner`
and `admin` roles hold, and the tenant is always the caller's own: no route takes a tenant
id. A key is a delegation, never a promotion, so a minted key may carry only scopes its
minter already holds. The plaintext is in the create response and nowhere else; the store
holds its hash. Each create and revoke is first recorded as an audit event in the tenant's
stream, and the key is written or revoked only once that event is stored.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from webbpulse.identity.api_keys import ApiKeyRecord, DynamoApiKeyStore, mint
from webbpulse.messages import forbidden, not_found, validation_failed

from waxtrail.domains.api_keys.audit import record_key_event
from waxtrail.domains.events.auth import Principal, api_key_store, authenticate
from waxtrail.domains.events.router import event_store
from waxtrail.domains.events.store import EventStore  # noqa: TC001

if TYPE_CHECKING:
    from webbpulse.tenancy import OrgPermission

    from waxtrail.domains.events.store import WriteResult

ADMIN_SCOPE: Final[OrgPermission] = "org:manage"
"""The scope a key needs to manage its tenant's keys: the tenancy `org:manage` permission."""

GrantableScope = Literal["events:read", "events:write", "org:manage"]

KEY_KIND: Final = "service"
"""The `webbpulse.identity.api_keys` kind of every key minted here: a machine, not a person."""

STREAM_BUSY_RETRY_SECONDS: Final = 1
"""The `Retry-After` sent when the tenant's audit stream was too contended to record a change."""

router = APIRouter(prefix="/v1/api-keys", tags=["api-keys"])


class CreateApiKey(BaseModel):
    """A request to mint one key in the caller's tenant."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    scopes: Annotated[list[GrantableScope], Field(min_length=1, max_length=3)]
    expires_at: AwareDatetime | None = None


class ApiKeyOut(BaseModel):
    """One key as a listing shows it: never its plaintext or its hash."""

    id: str
    name: str
    prefix: str
    scopes: list[str]
    created_at: str
    created_by: str | None = None
    expires_at: datetime | None = None
    last_used_at: str | None = None
    revoked_at: str | None = None


class CreatedApiKey(ApiKeyOut):
    """A freshly minted key, carrying its plaintext this once."""

    key: str


class ApiKeyList(BaseModel):
    """Every key of the caller's tenant, revoked and expired ones included."""

    keys: list[ApiKeyOut]


def require_admin(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
    """Require the `org:manage` scope.

    Args:
        principal: The authenticated caller.

    Returns:
        The same principal.

    Raises:
        HTTPException: 403 when the key lacks `org:manage`.
    """
    if ADMIN_SCOPE not in principal.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden("manage", "API keys"))
    return principal


def _key_out(record: ApiKeyRecord) -> ApiKeyOut:
    """Render one stored key for a response.

    Args:
        record: The stored key.

    Returns:
        Its response form.
    """
    return ApiKeyOut(
        id=record.revoke_handle,
        name=record.name,
        prefix=record.prefix,
        scopes=list(record.scopes),
        created_at=record.created_at,
        created_by=record.created_by,
        expires_at=datetime.fromtimestamp(record.expires_at, UTC) if record.expires_at else None,
        last_used_at=record.last_used_at or None,
        revoked_at=record.revoked_at or None,
    )


def _require_recorded(result: WriteResult) -> None:
    """Refuse the change when its audit event could not be stored.

    Args:
        result: The outcome of appending the change's audit event.

    Raises:
        HTTPException: 503 with `Retry-After` when the tenant's stream was too busy.
    """
    if result.status == "stream_busy":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The change could not be recorded in the audit stream. Retry it.",
            headers={"Retry-After": str(STREAM_BUSY_RETRY_SECONDS)},
        )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model_exclude_none=True,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The audit stream was busy; retry."}},
)
def create_api_key(
    body: CreateApiKey,
    principal: Annotated[Principal, Depends(require_admin)],
    keys: Annotated[DynamoApiKeyStore, Depends(api_key_store)],
    events: Annotated[EventStore, Depends(event_store)],
) -> CreatedApiKey:
    """Mint a key in the caller's tenant and return its plaintext, once.

    Args:
        body: The key's name, scopes and optional expiry.
        principal: The caller, holding `org:manage`.
        keys: The API key store.
        events: The event store the creation is recorded in.

    Returns:
        The new key with its plaintext, which is never retrievable again.

    Raises:
        HTTPException: 403 when a requested scope is one the caller does not hold, 422 for an
            expiry that is not in the future.
    """
    now = datetime.now(UTC)
    if not set(body.scopes) <= principal.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden("grant", "those scopes"))
    if body.expires_at is not None and body.expires_at <= now:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=validation_failed("expires_at"))
    minted = mint(
        user_id=f"{KEY_KIND}:{principal.tenant_id}",
        tenant_id=principal.tenant_id,
        scopes=body.scopes,
        name=body.name,
        expires_at=body.expires_at,
        kind=KEY_KIND,
        created_by=principal.key_id,
    )
    _require_recorded(record_key_event(events, principal, "created", minted.record, now))
    keys.put(minted.record)
    return CreatedApiKey(key=minted.plaintext, **_key_out(minted.record).model_dump())


@router.get("", response_model_exclude_none=True)
def list_api_keys(
    principal: Annotated[Principal, Depends(require_admin)],
    keys: Annotated[DynamoApiKeyStore, Depends(api_key_store)],
) -> ApiKeyList:
    """List every key of the caller's tenant, newest first.

    Args:
        principal: The caller, holding `org:manage`.
        keys: The API key store.

    Returns:
        The tenant's keys, without plaintexts or hashes.
    """
    records = sorted(keys.list_for_tenant(principal.tenant_id), key=lambda record: record.created_at, reverse=True)
    return ApiKeyList(keys=[_key_out(record) for record in records])


@router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No live key with this id in the caller's tenant."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The audit stream was busy; retry."},
    },
)
def revoke_api_key(
    key_id: str,
    principal: Annotated[Principal, Depends(require_admin)],
    keys: Annotated[DynamoApiKeyStore, Depends(api_key_store)],
    events: Annotated[EventStore, Depends(event_store)],
) -> Response:
    """Revoke one key of the caller's tenant; it fails authentication from its next request.

    Args:
        key_id: The key's id, as the listing shows it.
        principal: The caller, holding `org:manage`.
        keys: The API key store.
        events: The event store the revocation is recorded in.

    Returns:
        An empty 204.

    Raises:
        HTTPException: 404 for an unknown id, a key of another tenant, or one already revoked.
    """
    record = keys.get_by_id(principal.tenant_id, key_id)
    if record is None or record.is_revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found("API key"))
    _require_recorded(record_key_event(events, principal, "revoked", record, datetime.now(UTC)))
    if keys.revoke(record.key_hash) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found("API key"))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
