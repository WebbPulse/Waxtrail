"""`GET /v1/me`: tell a caller who it is, what it may do and which organizations it can read."""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from waxtrail.db import repository
from waxtrail.domains.events.auth import READ_SCOPE, Principal, authenticate
from waxtrail.domains.events.organizations import (
    InvalidOrganizationCursorError,
    OrganizationListing,
    OrganizationPage,
)
from waxtrail.settings import get_settings

DEFAULT_LIMIT: Final = 100
"""Organizations on a page when the caller names no limit."""

MAX_LIMIT: Final = 500
"""The most organizations one page may hold."""

INVALID_CURSOR: Final = "The cursor does not continue this listing; start again without it."
"""The 400 detail for a cursor this listing did not issue."""

router = APIRouter(prefix="/v1", tags=["identity"])


class MeResponse(BaseModel):
    """The caller, without any secret, and a page of the organizations it can read.

    Attributes:
        key_id: The key's id, or `user:` and the person's id.
        name: The key's label. Empty for a person.
        scopes: What the caller may do.
        organizations: The organizations it can read. Empty without `events:read`.
        next_cursor: Send this as `cursor` to read more organizations. Null on the last page.
    """

    key_id: str
    name: str
    scopes: list[str]
    organizations: list[str]
    next_cursor: str | None = None


def organization_listing() -> OrganizationListing:
    """Return the organization listing, a dependency tests can override.

    Returns:
        A listing over the event table.
    """
    return OrganizationListing(repository(get_settings()))


@router.get(
    "/me",
    response_model_exclude_none=True,
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "The cursor does not continue this listing."},
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
    },
)
async def read_me(
    *,
    principal: Annotated[Principal, Depends(authenticate)],
    organizations: Annotated[OrganizationListing, Depends(organization_listing)],
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> MeResponse:
    """Describe the calling key or signed-in person.

    Any valid credential may ask. The organizations are those its tenant has events for, and only a
    caller holding `events:read` is told them, because no other caller can read them.

    Args:
        principal: The caller; its tenant is the only one listed.
        organizations: The organization listing.
        cursor: The `next_cursor` of the previous page.
        limit: The most organizations on the page.

    Returns:
        The caller's id, name, scopes and organizations, with `next_cursor` when more may follow.

    Raises:
        HTTPException: 400 for a cursor this listing did not issue.
    """
    page = OrganizationPage(organization_ids=[])
    if READ_SCOPE in principal.scopes:
        try:
            page = await run_in_threadpool(organizations.page, principal.tenant_id, limit=limit, cursor=cursor)
        except InvalidOrganizationCursorError as error:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_CURSOR) from error
    return MeResponse(
        key_id=principal.key_id,
        name=principal.name,
        scopes=sorted(principal.scopes),
        organizations=page.organization_ids,
        next_cursor=page.cursor,
    )
