"""Tenant-scoped bearer authentication: an API key, a short-lived workload token or a person's session.

A bearer API key from `webbpulse.identity.api_keys` names exactly one tenant, and that
tenant is the only one the request can touch: the tenant id comes from the key, never from
the body. A workload token resolves to the same `Principal`, through the identity it was
issued for, so removing the identity ends the token. A signed-in person resolves to the same
`Principal` through their membership, which `waxtrail.domains.identity.membership` reads on
every request.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials  # noqa: TC002
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, verify
from webbpulse.messages import forbidden, unauthenticated

from waxtrail.db import repository
from waxtrail.domains.identity.membership import Member, bearer, is_session_token, session_member
from waxtrail.domains.workloads.store import WorkloadStore, is_token
from waxtrail.settings import get_settings

WRITE_SCOPE: Final = "events:write"
"""The scope a key needs to ingest events."""

READ_SCOPE: Final = "events:read"
"""The scope a key needs to read or verify events."""

MANAGE_SCOPE: Final = "org:manage"
"""The scope a key needs to manage its tenant's workload identities. No workload token carries it."""

GRANTABLE_SCOPES: Final = frozenset({READ_SCOPE, WRITE_SCOPE, MANAGE_SCOPE})
"""The scopes an API key may carry."""

PERSON_PREFIX: Final = "user:"
"""What marks a `Principal.key_id` as a person's user id instead of a credential's."""


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller.

    Attributes:
        tenant_id: The tenant the credential belongs to.
        key_id: The API key's revoke handle, the workload identity's id, or `user:` and a
            person's user id.
        name: The credential's display name, empty when it has none.
        scopes: What the caller may do.
        grantable: The scopes the caller may give a key or workload identity it creates. A
            machine may give only its own; a person who manages keys may give any.
    """

    tenant_id: str
    key_id: str
    name: str
    scopes: frozenset[str]
    grantable: frozenset[str]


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
                grantable=frozenset(identity.scopes),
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
            grantable=frozenset(record.scopes),
        )
    )


def _person(member: Member) -> Principal:
    """Give a signed-in person the scopes their role allows.

    Nobody writes events as a person: evidence comes from the machines a tenant trusts.

    Args:
        member: The person in their tenant.

    Returns:
        The caller.
    """
    allowed = {READ_SCOPE: "data:read", MANAGE_SCOPE: "org:manage"}
    scopes = frozenset(scope for scope, permission in allowed.items() if permission in member.permissions)
    return Principal(
        tenant_id=member.tenant_id,
        key_id=f"{PERSON_PREFIX}{member.user_id}",
        name="",
        scopes=scopes,
        grantable=GRANTABLE_SCOPES if MANAGE_SCOPE in scopes else scopes,
    )


def authenticate(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    store: Annotated[DynamoApiKeyStore, Depends(api_key_store)],
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
    member: Annotated[Member | None, Depends(session_member)],
) -> Principal:
    """Resolve the bearer API key, workload token or session to its tenant.

    Args:
        credentials: The `Authorization: Bearer` credentials, if any.
        store: The API key store.
        workloads: The workload store.
        member: The signed-in person, when the credential is a valid session token.

    Returns:
        The caller's principal.

    Raises:
        HTTPException: 401 when the credential is missing, unknown, revoked or expired.
    """
    principal = None if member is None else _person(member)
    if credentials is not None and not is_session_token(credentials.credentials):
        principal = _principal(credentials.credentials, store, workloads)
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
