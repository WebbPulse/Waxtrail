"""`GET /v1/events` lists one organization's events, newest first; `GET /v1/events/{seq}` reads one of them."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import AwareDatetime, BaseModel, JsonValue
from starlette.concurrency import run_in_threadpool
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.events.auth import Principal, require_read
from waxtrail.domains.events.query import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    EventFilter,
    EventQuery,
    InvalidCursorError,
    UnreadableEventError,
)
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from webbpulse.listing import ListTotal

    from waxtrail.domains.events.query import EventPage

TENANT_SHREDDED_QUERY = "This tenant's data was shredded, so its events can no longer be read."
"""The 403 detail for listing a shredded tenant's events."""

INVALID_CURSOR = "The cursor does not continue this listing; start again without it."
"""The 400 detail for a cursor that does not open for the listing it was sent with."""

UNREADABLE_EVENT = "An event failed its integrity check; run GET /v1/verify on this organization."
"""The 409 detail for an event that does not open or whose index attributes were changed."""

EVENT_NOT_FOUND = "This organization has no event at that sequence."
"""The 404 detail for a sequence the caller's stream does not hold."""

MAX_SEQ: Final = 2**53 - 1
"""The highest sequence a request may name: the largest integer JSON clients carry exactly."""

router = APIRouter(prefix="/v1", tags=["events"])


class EventListResponse(BaseModel):
    """One page of events, newest first, with how many the listing holds when that was asked for.

    Attributes:
        events: The events.
        next_cursor: Send this as `cursor` to read the next page. Absent or null on the last page.
        total: How many events match, when `include_total` was set.
        total_is_lower_bound: Whether there may be more matching events than `total`.
    """

    events: list[dict[str, JsonValue]]
    next_cursor: str | None = None
    total: int | None = None
    total_is_lower_bound: bool | None = None


def event_query() -> EventQuery:
    """Return the event query, a dependency tests can override.

    Returns:
        A query over the event table.
    """
    return EventQuery(repository(get_settings()), get_keyring())


@router.get(
    "/events",
    response_model_exclude_none=True,
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "The cursor does not continue this listing."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
        status.HTTP_409_CONFLICT: {"description": "A listed event failed its integrity check."},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "A filter is malformed or the time range is empty."},
    },
)
async def list_events(  # noqa: PLR0913
    *,
    principal: Annotated[Principal, Depends(require_read)],
    query: Annotated[EventQuery, Depends(event_query)],
    organization_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[^#]+$")],
    actor: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    action: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    target_type: Annotated[str | None, Query(min_length=1, max_length=128, pattern=r"^[^#]+$")] = None,
    target_id: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    occurred_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    occurred_before: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    include_total: Annotated[bool, Query()] = False,
) -> EventListResponse:
    """List one organization's events, newest first, narrowed by any of the filters.

    Args:
        principal: The caller, holding `events:read`; its tenant is the only one read.
        query: The event query.
        organization_id: The organization whose events are listed.
        actor: Only events by this actor id.
        action: Only events of this action.
        target_type: Only events on targets of this type.
        target_id: Only events on this target id; needs `target_type`.
        occurred_from: Only events that occurred at or after this time.
        occurred_before: Only events that occurred before this time.
        cursor: The `next_cursor` of the previous page of this listing.
        limit: The most events on the page.
        include_total: Also count every event the filters match, which reads more of the index.

    Returns:
        The page, with `next_cursor` when more events may follow. With `include_total`, `total`
        is the number of matching events, or at least that many when `total_is_lower_bound`.

    Raises:
        HTTPException: 422 for `target_id` without `target_type` or an empty time range, 400
            for a cursor from another listing, 403 for a shredded tenant, 409 for an event that
            fails its integrity check.
    """
    if target_id is not None and target_type is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="target_id needs target_type.")
    if occurred_from is not None and occurred_before is not None and occurred_before <= occurred_from:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="to must be after from.")
    filters = EventFilter(
        organization_id=organization_id,
        actor_id=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        occurred_from=occurred_from,
        occurred_before=occurred_before,
    )
    try:
        page: EventPage = await run_in_threadpool(
            query.list_events, principal.tenant_id, filters, limit=limit, cursor=cursor
        )
        total: ListTotal | None = (
            await run_in_threadpool(query.count_events, principal.tenant_id, filters) if include_total else None
        )
    except InvalidCursorError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_CURSOR) from error
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_QUERY) from error
    except UnreadableEventError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=UNREADABLE_EVENT) from error
    return EventListResponse(
        events=page.events,
        next_cursor=page.cursor,
        total=None if total is None else total.count,
        total_is_lower_bound=None if total is None else total.is_lower_bound,
    )


@router.get(
    "/events/{seq}",
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
        status.HTTP_404_NOT_FOUND: {"description": "The organization has no event at that sequence."},
        status.HTTP_409_CONFLICT: {"description": "The event failed its integrity check."},
    },
)
async def read_event(
    principal: Annotated[Principal, Depends(require_read)],
    query: Annotated[EventQuery, Depends(event_query)],
    seq: Annotated[int, Path(ge=1, le=MAX_SEQ)],
    organization_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[^#]+$")],
) -> dict[str, JsonValue]:
    """Read one event by its sequence, exactly as a row of `GET /v1/events`.

    Args:
        principal: The caller, holding `events:read`; its tenant is the only one read.
        query: The event query.
        seq: The event's sequence within the organization's stream.
        organization_id: The organization whose stream holds the event.

    Returns:
        The event.

    Raises:
        HTTPException: 404 when the caller's stream has no such event, 403 for a shredded
            tenant, 409 when the event fails its integrity check.
    """
    try:
        event = await run_in_threadpool(query.read_event, principal.tenant_id, organization_id, seq)
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_QUERY) from error
    except UnreadableEventError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=UNREADABLE_EVENT) from error
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=EVENT_NOT_FOUND)
    return event
