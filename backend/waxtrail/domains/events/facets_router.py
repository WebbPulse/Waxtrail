"""`GET /v1/facets` lists the actions and target types one organization's events can be filtered by."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.events.auth import Principal, require_read
from waxtrail.domains.events.facets import FacetListing
from waxtrail.domains.events.query_router import TENANT_SHREDDED_QUERY
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

router = APIRouter(prefix="/v1", tags=["events"])


class FacetsResponse(BaseModel):
    """The values an organization's events can be filtered by.

    Attributes:
        organization_id: The organization.
        actions: The actions its events have used.
        target_types: The target types its events have used.
        truncated: Whether either list was cut short.
    """

    organization_id: str
    actions: list[str]
    target_types: list[str]
    truncated: bool


def facet_listing() -> FacetListing:
    """Return the facet listing, a dependency tests can override.

    Returns:
        A listing over the event table.
    """
    return FacetListing(repository(get_settings()), get_keyring())


@router.get(
    "/facets",
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
    },
)
async def list_facets(
    principal: Annotated[Principal, Depends(require_read)],
    listing: Annotated[FacetListing, Depends(facet_listing)],
    organization_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[^#]+$")],
) -> FacetsResponse:
    """List the actions and target types an organization has recorded, each alphabetically.

    Args:
        principal: The caller, holding `events:read`; its tenant is the only one read.
        listing: The facet listing.
        organization_id: The organization.

    Returns:
        Both lists, with `truncated` set when either holds only the first of its values.

    Raises:
        HTTPException: 403 when the tenant was shredded.
    """
    try:
        facets = await run_in_threadpool(listing.read, principal.tenant_id, organization_id)
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_QUERY) from error
    return FacetsResponse(
        organization_id=organization_id,
        actions=facets.actions,
        target_types=facets.target_types,
        truncated=facets.truncated,
    )
