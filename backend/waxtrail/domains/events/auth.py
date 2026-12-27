"""Tenant-scoped API key authentication for the event routes.

A bearer API key from `webbpulse.identity.api_keys` names exactly one tenant, and that
tenant is the only one the request can touch: the tenant id comes from the key, never from
the body. Short-lived workload tokens (AUDIT-17) will resolve to the same `Principal`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, verify
from webbpulse.messages import forbidden, unauthenticated

from waxtrail.db import repository
from waxtrail.settings import get_settings

WRITE_SCOPE: Final = "events:write"
"""The scope a key needs to ingest events."""

READ_SCOPE: Final = "events:read"
"""The scope a key needs to read or verify events."""

_bearer = HTTPBearer(auto_error=False, description="A Waxtrail API key.")


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller.

    Attributes:
        tenant_id: The tenant the credential belongs to.
        key_id: The credential's revoke handle, for logs.
        name: The credential's display name, empty when it was minted without one.
        scopes: The scopes the credential carries.
    """

    tenant_id: str
    key_id: str
    name: str
    scopes: frozenset[str]


def api_key_store() -> DynamoApiKeyStore:
    """Return the store over the `api-keys` table, a dependency tests can override.

    Returns:
        The API key store for the configured environment.
    """
    return DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))


def authenticate(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    store: Annotated[DynamoApiKeyStore, Depends(api_key_store)],
) -> Principal:
    """Resolve the bearer API key to its tenant.

    Args:
        credentials: The `Authorization: Bearer` credentials, if any.
        store: The API key store.

    Returns:
        The caller's principal.

    Raises:
        HTTPException: 401 when the key is missing, unknown, revoked or expired.
    """
    record = None if credentials is None else verify(credentials.credentials, store)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=unauthenticated(),
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Principal(
        tenant_id=record.tenant_id,
        key_id=record.revoke_handle,
        name=record.name,
        scopes=frozenset(record.scopes),
    )


def require_write(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
    """Require the `events:write` scope.

    Args:
        principal: The authenticated caller.

    Returns:
        The same principal.

    Raises:
        HTTPException: 403 when the key lacks `events:write`.
    """
    if WRITE_SCOPE not in principal.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden("write", "events"))
    return principal


def require_read(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
    """Require the `events:read` scope.

    Args:
        principal: The authenticated caller.

    Returns:
        The same principal.

    Raises:
        HTTPException: 403 when the key lacks `events:read`.
    """
    if READ_SCOPE not in principal.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden("read", "events"))
    return principal
