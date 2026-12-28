"""Resolve a signed-in person's session token to the one tenant they belong to and what their role allows.

The token says only who is calling. The tenant and role are read from the org directory on
every request, with strongly consistent reads, so removing a membership or changing a role
applies to the next request even though the token itself is still valid.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Annotated, Final, get_args

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool
from webbpulse.config import DEPLOYED_ENVIRONMENTS
from webbpulse.dynamodb import Repository
from webbpulse.identity import InvalidToken, TokenService, is_browser_session
from webbpulse.identity.local_signer import signing_client
from webbpulse.tenancy.core import OrgPermission, can_in_org
from webbpulse.tenancy.store import DynamoOrgDirectory

from waxtrail.db import DIRECTORY_TABLE, MEMBERS_TABLE
from waxtrail.domains.identity.issuer import build_identity_settings, issuer_configured
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from webbpulse.dynamodb import Item, Key

NO_TENANT: Final = "You are signed in, but you do not belong to an active Waxtrail tenant."
"""The 403 detail for a person with no live membership."""

SEVERAL_TENANTS: Final = "You belong to more than one Waxtrail tenant, and choosing between them is not supported yet."
"""The 403 detail for a person whose tenant would be ambiguous."""

CLOSED_STATUSES: Final = frozenset({"deleting", "deleted"})
"""The org statuses that end every member's access."""

TOKEN_DOTS: Final = 2
"""The dots in a signed token; no API key or workload token contains any."""

bearer: Final = HTTPBearer(
    auto_error=False, description="A Waxtrail API key, a workload token or a signed-in person's access token."
)
"""The bearer credential every authenticated route reads."""


@dataclass(frozen=True, slots=True)
class Member:
    """A signed-in person acting in their tenant.

    Attributes:
        user_id: The person's id.
        tenant_id: The tenant they belong to.
        permissions: What their role allows in the tenant's current status.
    """

    user_id: str
    tenant_id: str
    permissions: frozenset[OrgPermission]


class ConsistentRepository(Repository):
    """A repository whose single reads are strongly consistent unless told otherwise."""

    def get(self, key: Key, *, consistent: bool = True) -> Item | None:
        """Fetch one item by its full primary key.

        Args:
            key: The primary key.
            consistent: Whether to read the latest write, true by default.

        Returns:
            The item, or None when it is absent.
        """
        return super().get(key, consistent=consistent)


def org_directory() -> DynamoOrgDirectory:
    """Return the org directory, a dependency tests can override.

    Returns:
        The directory over this deployment's `org-directory` and `org-members` tables.
    """
    settings = get_settings()

    def table(name: str) -> ConsistentRepository:
        """Open one of the directory's tables.

        Args:
            name: The table's logical name.

        Returns:
            The repository.
        """
        return ConsistentRepository(
            name, prefix=settings.dynamodb_table_prefix, endpoint_url=settings.dynamodb_endpoint_url
        )

    return DynamoOrgDirectory(table(DIRECTORY_TABLE), table(MEMBERS_TABLE))


@cache
def token_service() -> TokenService | None:
    """Return the issuer's token verifier, which caches its signing keys for the life of the process.

    Returns:
        The verifier, or None for a deployed function with no issuer, which accepts no session.
    """
    settings = get_settings()
    if settings.environment in DEPLOYED_ENVIRONMENTS and not issuer_configured():
        return None
    identity = build_identity_settings(settings)
    return TokenService(identity, signing_client(identity))


def is_session_token(credential: str) -> bool:
    """Tell a signed token from an API key or workload token by its shape.

    Args:
        credential: The bearer credential.

    Returns:
        True when it can only be a signed token.
    """
    return credential.count(".") == TOKEN_DOTS


def session_user(token: str) -> str | None:
    """Verify a session token and name the person it was issued to.

    Args:
        token: The access token.

    Returns:
        The user id, or None when the token is not a valid browser session of this issuer.
    """
    service = token_service()
    if service is None:
        return None
    try:
        claims = service.verify_access_token(token)
    except InvalidToken:
        return None
    if not is_browser_session(claims, service.settings.audience):
        return None
    return str(claims["sub"])


async def find_member(directory: DynamoOrgDirectory, user_id: str) -> Member:
    """Find the one live tenant a person belongs to.

    The list of a person's tenants may lag a moment behind, so each one is confirmed by the
    membership itself before it counts.

    Args:
        directory: The org directory.
        user_id: The person.

    Returns:
        The person in their tenant.

    Raises:
        HTTPException: 403 when they belong to no live tenant, or to more than one.
    """
    members: list[Member] = []
    for listed in await directory.orgs_for_user(user_id):
        membership = await directory.get_membership(listed.org_id, user_id)
        org = await directory.get_org(listed.org_id)
        if membership is None or org is None or org.status in CLOSED_STATUSES:
            continue
        allowed: tuple[OrgPermission, ...] = get_args(OrgPermission)
        members.append(
            Member(
                user_id=user_id,
                tenant_id=org.org_id,
                permissions=frozenset(
                    permission for permission in allowed if can_in_org(membership.role, org.status, permission)
                ),
            )
        )
    if not members:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NO_TENANT)
    if len(members) > 1:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=SEVERAL_TENANTS)
    return members[0]


async def session_member(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    directory: Annotated[DynamoOrgDirectory, Depends(org_directory)],
) -> Member | None:
    """Resolve a session token to the person's tenant.

    Args:
        credentials: The `Authorization: Bearer` credentials, if any.
        directory: The org directory.

    Returns:
        The person in their tenant, or None when the credential is not a valid session token.

    Raises:
        HTTPException: 403 when the person belongs to no live tenant, or to more than one.
    """
    if credentials is None or not is_session_token(credentials.credentials):
        return None
    user_id = await run_in_threadpool(session_user, credentials.credentials)
    return None if user_id is None else await find_member(directory, user_id)
