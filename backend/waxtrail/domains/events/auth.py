"""Tenant-scoped bearer authentication: an API key or a short-lived workload token.

A bearer API key from `webbpulse.identity.api_keys` names exactly one tenant, and that
tenant is the only one the request can touch: the tenant id comes from the key, never from
the body. A workload token resolves to the same `Principal`, through the identity it was
issued for, so removing the identity ends the token.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, verify
from webbpulse.messages import forbidden, unauthenticated

from waxtrail.db import repository
from waxtrail.domains.workloads.store import WorkloadStore, is_token
from waxtrail.settings import get_settings

WRITE_SCOPE: Final = "events:write"
"""The scope a key needs to ingest events."""

READ_SCOPE: Final = "events:read"
"""The scope a key needs to read or verify events."""

MANAGE_SCOPE: Final = "org:manage"
"""The scope a key needs to manage its tenant's workload identities. No token carries it."""

_bearer = HTTPBearer(auto_error=False, description="A Waxtrail API key or workload token.")


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller.

    Attributes:
        tenant_id: The tenant the credential belongs to.
        key_id: The API key's revoke handle, or the workload identity's id.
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


def workload_store() -> WorkloadStore:
    """Return the store of workload identities and tokens, a dependency tests can override.

    Returns:
        The store over the event table.
    """
    return WorkloadStore(repository(get_settings()))


def _principal(credential: str, keys: DynamoApiKeyStore, workloads: WorkloadStore) -> Principal | None:
    """Resolve a bearer credential.

    Args:
        credential: The API key or workload token.
        keys: The API key store.
        workloads: The workload store.

    Returns:
        The caller, or None when the credential does not work.
    """
    if is_token(credential):
        identity = workloads.resolve(credential, datetime.now(UTC))
        return (
            None
            if identity is None
            else Principal(
                tenant_id=identity.tenant_id,
                key_id=identity.identity_id,
                name=identity.name,
                scopes=frozenset(identity.scopes),
            )
        )
    record = verify(credential, keys)
    return (
        None
        if record is None
        else Principal(
            tenant_id=record.tenant_id,
            key_id=record.revoke_handle,
            name=record.name,
            scopes=frozenset(record.scopes),
        )
    )


def authenticate(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    store: Annotated[DynamoApiKeyStore, Depends(api_key_store)],
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
) -> Principal:
    """Resolve the bearer API key or workload token to its tenant.

    Args:
        credentials: The `Authorization: Bearer` credentials, if any.
        store: The API key store.
        workloads: The workload store.

    Returns:
        The caller's principal.

    Raises:
        HTTPException: 401 when the credential is missing, unknown, revoked or expired.
    """
    principal = None if credentials is None else _principal(credentials.credentials, store, workloads)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=unauthenticated(),
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal


def require_manage(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
    """Require the `org:manage` scope.

    Args:
        principal: The authenticated caller.

    Returns:
        The same principal.

    Raises:
        HTTPException: 403 when the key lacks `org:manage`.
    """
    if MANAGE_SCOPE not in principal.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden("manage", "workload identities"))
    return principal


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
