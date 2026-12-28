"""`/v1/webhook-destinations`: where a tenant has its events sent as they are recorded.

A tenant admin gives an HTTPS address and gets back a signing secret, once. From then on
every event recorded in any of the tenant's organizations is posted there, signed, as the
same JSON `GET /v1/events/{seq}` returns. The address must resolve to public addresses only,
which is checked here and again on every delivery.
"""

from __future__ import annotations

from datetime import datetime
from functools import partial
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, StringConstraints
from starlette.concurrency import run_in_threadpool
from webbpulse.http.safe_client import UnsafeDestination, parse_destination, vet_url
from webbpulse.tenancy import OrgShredded

from waxtrail.domains.events.auth import Principal, require_manage
from waxtrail.domains.events.query_router import TENANT_SHREDDED_QUERY
from waxtrail.domains.events.router import TENANT_SHREDDED
from waxtrail.domains.webhooks.changes import (
    DestinationChangedError,
    DestinationChanges,
    destination_changes,
    destination_store,
)
from waxtrail.domains.webhooks.store import DestinationStore, WebhookDestination, open_endpoints
from waxtrail.sealing import SealingKeyring, get_keyring

MAX_DESTINATIONS: Final = 10
"""The most live destinations one tenant may have, each of which gets every event."""

NO_SUCH_DESTINATION: Final = "There is no such webhook destination."
"""The 404 detail, the same for another tenant's destination as for none."""

DESTINATION_CHANGED: Final = "The destination was changed or removed meanwhile. List your destinations and try again."
"""The 409 detail of a rotation that lost to another change."""

REFUSED_ADDRESSES: Final = {
    "dns_failure": "The address's host could not be found.",
    "non_public": "The address must be on the public internet.",
}
"""The 422 detail for an address, by why it was refused."""

INVALID_ADDRESS: Final = "The address must be a plain https URL with no username or password."
"""The 422 detail for an address that is not a usable URL."""

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
"""A destination's label."""

Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
"""The URL events are sent to."""

router = APIRouter(prefix="/v1", tags=["webhooks"])


class CreateDestinationRequest(BaseModel):
    """Have every event sent to an address.

    Attributes:
        name: A label to recognise the destination by.
        url: The HTTPS address to post events to.
    """

    model_config = ConfigDict(extra="forbid")

    name: Name
    url: Address


class DestinationResponse(BaseModel):
    """A webhook destination.

    Attributes:
        destination_id: The destination's id.
        name: The destination's label.
        url: The address events are posted to, without its query string.
        created_at: When it was created.
        created_by: The id of the API key that created it.
    """

    destination_id: str
    name: str
    url: str
    created_at: datetime
    created_by: str


class SecretResponse(BaseModel):
    """A signing secret, the only time it is shown.

    Attributes:
        signing_secret: The secret that signs every delivery from now on.
    """

    signing_secret: str


class CreatedDestinationResponse(DestinationResponse, SecretResponse):
    """A new destination and its signing secret.

    Attributes:
        destination_id: The destination's id.
        name: The destination's label.
        url: The address events are posted to, without its query string.
        created_at: When it was created.
        created_by: The id of the API key that created it.
        signing_secret: The secret that signs every delivery. It is not shown again.
    """


class DestinationsResponse(BaseModel):
    """Every live destination of the tenant, oldest first.

    Attributes:
        items: The destinations.
    """

    items: list[DestinationResponse]


def _described(destination: WebhookDestination, url: str) -> DestinationResponse:
    """Describe a destination to its tenant.

    Args:
        destination: The destination.
        url: Its address.

    Returns:
        The response body.
    """
    return DestinationResponse(
        destination_id=destination.destination_id,
        name=destination.name,
        url=url.split("#", 1)[0].split("?", 1)[0],
        created_at=datetime.fromisoformat(destination.created_at),
        created_by=destination.created_by,
    )


def _public_host(url: str) -> str:
    """Check that an address may be sent to.

    Args:
        url: The address.

    Returns:
        The address's host.

    Raises:
        HTTPException: 422 when it is not a plain HTTPS URL on the public internet.
    """
    try:
        vet_url(url)
        return parse_destination(url).host
    except UnsafeDestination as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=REFUSED_ADDRESSES.get(error.category, INVALID_ADDRESS),
        ) from None


def _create(
    body: CreateDestinationRequest, principal: Principal, changes: DestinationChanges
) -> CreatedDestinationResponse:
    """Create a destination in the caller's tenant.

    Args:
        body: The label and address.
        principal: The admin key.
        changes: What makes the change.

    Returns:
        The destination with its secret.

    Raises:
        HTTPException: 409 when the tenant has as many destinations as it may, or 422 for an
            address that may not be sent to.
    """
    if len(changes.destinations.live(principal.tenant_id)) >= MAX_DESTINATIONS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A tenant may have at most {MAX_DESTINATIONS} webhook destinations.",
        )
    host = _public_host(body.url)
    destination, endpoint = changes.create(principal, name=body.name, url=body.url, host=host)
    return CreatedDestinationResponse(
        **_described(destination, endpoint.url).model_dump(), signing_secret=endpoint.secret
    )


async def _owned(destinations: DestinationStore, principal: Principal, destination_id: str) -> WebhookDestination:
    """Read one of the caller's destinations.

    Args:
        destinations: The destination store.
        principal: The caller.
        destination_id: The id it sent.

    Returns:
        The live destination.

    Raises:
        HTTPException: 404 when the caller's tenant has no such live destination.
    """
    destination = await run_in_threadpool(destinations.find, principal.tenant_id, destination_id)
    if destination is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_SUCH_DESTINATION)
    return destination


@router.post(
    "/webhook-destinations",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage`, or the tenant was shredded."},
        status.HTTP_409_CONFLICT: {"description": "The tenant has as many destinations as it may."},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "The address is not a public HTTPS URL."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The change could not be recorded. Retry it."},
    },
)
async def create_destination(
    body: CreateDestinationRequest,
    response: Response,
    principal: Annotated[Principal, Depends(require_manage)],
    changes: Annotated[DestinationChanges, Depends(destination_changes)],
) -> CreatedDestinationResponse:
    """Send every event recorded from now on to an address, signed with a new secret.

    Each delivery is a POST of the event as `GET /v1/events/{seq}` returns it. The
    `X-Webhook-Signature` header is `sha256=` and the hex HMAC-SHA256, under the secret, of
    the `X-Webhook-Timestamp` header, a full stop and the raw body. Answer with any 2xx within 10
    seconds. Anything else is retried with growing gaps for about 10 hours. An event can
    arrive more than once or out of order, so tell repeats apart by the event's `id`.

    Args:
        body: The label and address.
        response: The response, marked as not to be cached.
        principal: The caller, holding `org:manage`.
        changes: What makes the change.

    Returns:
        The destination and its signing secret, which is not shown again.

    Raises:
        HTTPException: 403 when the caller's tenant was shredded.
    """
    try:
        created = await run_in_threadpool(_create, body, principal, changes)
    except OrgShredded:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED) from None
    response.headers["Cache-Control"] = "no-store"
    return created


@router.get(
    "/webhook-destinations",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage`, or the tenant was shredded."},
    },
)
async def list_destinations(
    principal: Annotated[Principal, Depends(require_manage)],
    destinations: Annotated[DestinationStore, Depends(destination_store)],
    keyring: Annotated[SealingKeyring, Depends(get_keyring)],
) -> DestinationsResponse:
    """List where the caller's tenant has its events sent.

    Args:
        principal: The caller, holding `org:manage`.
        destinations: The destination store.
        keyring: The tenant keyring.

    Returns:
        Every live destination, oldest first, never with its secret.

    Raises:
        HTTPException: 403 when the caller's tenant was shredded.
    """
    live = await run_in_threadpool(destinations.live, principal.tenant_id)
    try:
        endpoints = await run_in_threadpool(open_endpoints, keyring, principal.tenant_id, live)
    except OrgShredded:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_QUERY) from None
    return DestinationsResponse(
        items=[_described(destination, endpoint.url) for destination, endpoint in zip(live, endpoints, strict=True)]
    )


@router.post(
    "/webhook-destinations/{destination_id}/rotate-secret",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage`, or the tenant was shredded."},
        status.HTTP_404_NOT_FOUND: {"description": "The tenant has no such live destination."},
        status.HTTP_409_CONFLICT: {"description": "The destination was changed or removed meanwhile."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The change could not be recorded. Retry it."},
    },
)
async def rotate_destination_secret(
    destination_id: str,
    response: Response,
    principal: Annotated[Principal, Depends(require_manage)],
    changes: Annotated[DestinationChanges, Depends(destination_changes)],
) -> SecretResponse:
    """Give a destination a new signing secret, which replaces the old one at once.

    Args:
        destination_id: The destination.
        response: The response, marked as not to be cached.
        principal: The caller, holding `org:manage`.
        changes: What makes the change.

    Returns:
        The new secret, which is not shown again.

    Raises:
        HTTPException: 404 when the caller's tenant has no such live destination, 409 when it
            was changed meanwhile, 403 when the tenant was shredded.
    """
    destination = await _owned(changes.destinations, principal, destination_id)
    try:
        endpoint = await run_in_threadpool(partial(changes.rotate_secret, destination, actor_id=principal.key_id))
    except OrgShredded:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED) from None
    except DestinationChangedError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=DESTINATION_CHANGED) from None
    response.headers["Cache-Control"] = "no-store"
    return SecretResponse(signing_secret=endpoint.secret)


@router.delete(
    "/webhook-destinations/{destination_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage`."},
        status.HTTP_404_NOT_FOUND: {"description": "The tenant has no such live destination."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The change could not be recorded. Retry it."},
    },
)
async def remove_destination(
    destination_id: str,
    principal: Annotated[Principal, Depends(require_manage)],
    changes: Annotated[DestinationChanges, Depends(destination_changes)],
) -> None:
    """Stop sending events to a destination, those still being retried included.

    Args:
        destination_id: The destination.
        principal: The caller, holding `org:manage`.
        changes: What makes the change.

    Raises:
        HTTPException: 404 when the caller's tenant has no such live destination.
    """
    destination = await _owned(changes.destinations, principal, destination_id)
    await run_in_threadpool(partial(changes.remove, destination, actor_id=principal.key_id))
