"""`POST /v1/events`: authenticated, rate-limited, idempotent batch ingest.

The body is read and decoded here rather than by FastAPI, so one invalid event is reported
by index while its valid neighbours are stored. The response is 200 with a result per
event, or 422 when every event is invalid.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from webbpulse.messages import rate_limited, validation_failed
from webbpulse.ratelimit import RateLimiter, rate_limit_headers
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID
from waxtrail.domains.events.auth import Principal, require_write
from waxtrail.domains.events.facets import remembered_facets
from waxtrail.domains.events.schema import EventError, EventIn, ValidatedEvent, request_body_schema, validate_event
from waxtrail.domains.events.store import EventStore, WriteResult
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

MAX_BODY_BYTES: Final = 1024 * 1024
"""The largest request body accepted."""

MAX_EVENTS: Final = 100
"""The most events one batch may carry."""

RATE_LIMIT_NAMESPACE: Final = "ingest"
"""The rate limiter namespace for ingest requests, counted per tenant."""

TENANT_SHREDDED: Final = "This tenant's data was shredded, so it can no longer record events."
"""The 403 detail for a shredded tenant."""

RESERVED_ACTION_PREFIX: Final = f"{SYSTEM_ORGANIZATION_ID}."
"""What the actions of Waxtrail's own events start with, which no caller may record."""


router = APIRouter(prefix="/v1", tags=["events"])

EventStatus = Literal["created", "duplicate", "invalid", "stream_busy"]


class ResultError(BaseModel):
    """One field-level error or warning on one event.

    Attributes:
        loc: The path to the field.
        code: What is wrong, as a stable code such as `too_large`.
        msg: What is wrong, as a sentence.
    """

    loc: list[str | int]
    code: str
    msg: str


class EventResult(BaseModel):
    """The outcome of one submitted event, by its index in the batch.

    Attributes:
        index: The event's place in the batch, from 0.
        status: What happened to the event. Send a `stream_busy` one again.
        id: The stored event's id.
        seq: The event's place in its organization's chain, from 1.
        hash: The event's hash in the chain.
        errors: Why the event was refused.
        warnings: What was odd about an event that was stored anyway.
    """

    index: int
    status: EventStatus
    id: str | None = None
    seq: int | None = None
    hash: str | None = None
    errors: list[ResultError] | None = None
    warnings: list[ResultError] | None = None


class IngestResponse(BaseModel):
    """One result per submitted event, in request order.

    Attributes:
        results: One result for each event.
    """

    results: list[EventResult]


def event_store() -> EventStore:
    """Return the event store, a dependency tests can override.

    Returns:
        The store over the event table, sealing with the process-wide tenant keyring.
    """
    return EventStore(repository(get_settings()), get_keyring(), remembered=remembered_facets())


def rate_limiter() -> RateLimiter:
    """Return the ingest rate limiter, a dependency tests can override.

    Returns:
        The limiter over the `rate-limits` table.
    """
    settings = get_settings()
    return RateLimiter(
        namespace=RATE_LIMIT_NAMESPACE,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
        on_error="open",
    )


def limited_writer(
    principal: Annotated[Principal, Depends(require_write)],
    limiter: Annotated[RateLimiter, Depends(rate_limiter)],
) -> Principal:
    """Count the request against its tenant's ingest limit.

    Args:
        principal: The caller, already holding `events:write`.
        limiter: The ingest rate limiter.

    Returns:
        The same principal.

    Raises:
        HTTPException: 429 with `Retry-After` when the tenant is over its limit.
    """
    settings = get_settings()
    decision = limiter.check(
        principal.tenant_id,
        limit=settings.ingest_rate_limit,
        window_seconds=settings.ingest_rate_window_seconds,
    )
    if not decision.allowed:
        headers = rate_limit_headers(decision, policy_name=RATE_LIMIT_NAMESPACE)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=rate_limited(retry_after=decision.reset_after),
            headers={**headers, "Retry-After": str(decision.reset_after)},
        )
    return principal


def _reject_constant(name: str) -> None:
    """Refuse the non-standard JSON constants Python's decoder accepts by default.

    Args:
        name: The constant, `NaN`, `Infinity` or `-Infinity`.

    Raises:
        ValueError: Always.
    """
    message = f"{name} is not valid JSON."
    raise ValueError(message)


def _too_large() -> HTTPException:
    """Build the 413 for a body over `MAX_BODY_BYTES`.

    Returns:
        The exception to raise.
    """
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"The request body is over {MAX_BODY_BYTES} bytes.",
    )


async def _read_events(request: Request) -> list[object]:
    """Read, size-check and decode the batch envelope.

    Args:
        request: The incoming request.

    Returns:
        The raw events, between 1 and `MAX_EVENTS` of them.

    Raises:
        HTTPException: 413 for a body over `MAX_BODY_BYTES`, 422 for anything but
            `{"events": [...]}` with 1 to `MAX_EVENTS` entries.
    """
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _too_large()
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise _too_large()
    try:
        decoded: object = json.loads(body, parse_constant=_reject_constant)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=validation_failed("the request body")
        ) from error
    if not isinstance(decoded, dict) or set(decoded) != {"events"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The body must be an object with exactly one key, events.",
        )
    events = decoded["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"events must be a list of 1 to {MAX_EVENTS} events.",
        )
    return list(events)


def _errors(errors: tuple[EventError, ...] | list[EventError]) -> list[ResultError]:
    """Render event errors for the response.

    Args:
        errors: The errors or warnings.

    Returns:
        Their response form.
    """
    return [ResultError(loc=list(error.loc), code=error.code, msg=error.msg) for error in errors]


def _reserved_errors(event: EventIn) -> list[EventError]:
    """Refuse an event that claims to be one of Waxtrail's own.

    Waxtrail records key changes and chain checks in each tenant's `waxtrail` stream. A caller
    who could write there could forge that evidence, or claim its idempotency key first.

    Args:
        event: The submitted event.

    Returns:
        One error per reserved field, empty for an ordinary event.
    """
    errors: list[EventError] = []
    if event.organization_id == SYSTEM_ORGANIZATION_ID:
        errors.append(
            EventError(
                loc=("organization_id",),
                code="reserved",
                msg=f"The organization {SYSTEM_ORGANIZATION_ID} is kept for Waxtrail's own events.",
            )
        )
    if event.action.startswith(RESERVED_ACTION_PREFIX):
        errors.append(
            EventError(
                loc=("action",),
                code="reserved",
                msg=f"Actions starting with {RESERVED_ACTION_PREFIX} are kept for Waxtrail's own events.",
            )
        )
    return errors


def _checked(raw: object, received_at: datetime) -> ValidatedEvent | list[EventError]:
    """Validate one event a caller submitted.

    Args:
        raw: The decoded event.
        received_at: When the batch arrived.

    Returns:
        The accepted event, or every error found in it.
    """
    outcome = validate_event(raw, received_at=received_at)
    if not isinstance(outcome, ValidatedEvent):
        return outcome
    return _reserved_errors(outcome.event) or outcome


def _ingest(raw_events: list[object], tenant_id: str, store: EventStore, received_at: datetime) -> list[EventResult]:
    """Validate every event, store the valid ones and build the per-event results.

    Args:
        raw_events: The decoded events.
        tenant_id: The caller's tenant.
        store: The event store.
        received_at: When the batch arrived.

    Returns:
        One result per event, in request order.
    """
    checked = [_checked(raw, received_at) for raw in raw_events]
    valid = [(index, outcome) for index, outcome in enumerate(checked) if isinstance(outcome, ValidatedEvent)]
    written: dict[int, WriteResult] = store.append_batch(tenant_id, valid, received_at=received_at) if valid else {}
    results: list[EventResult] = []
    for index, outcome in enumerate(checked):
        if not isinstance(outcome, ValidatedEvent):
            results.append(EventResult(index=index, status="invalid", errors=_errors(outcome)))
            continue
        stored = written[index]
        results.append(
            EventResult(
                index=index,
                status=stored.status,
                id=stored.id,
                seq=stored.seq,
                hash=stored.hash,
                warnings=_errors(outcome.warnings) or None,
            )
        )
    return results


@router.post(
    "/events",
    response_model_exclude_none=True,
    responses={
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": IngestResponse},
        status.HTTP_403_FORBIDDEN: {"description": "The tenant was shredded, so it can no longer record events."},
        status.HTTP_413_CONTENT_TOO_LARGE: {"description": "The body is over 1 MiB."},
        status.HTTP_429_TOO_MANY_REQUESTS: {"description": "The tenant is over its ingest rate limit."},
    },
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": request_body_schema()}}}
    },
)
async def ingest_events(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(limited_writer)],
    store: Annotated[EventStore, Depends(event_store)],
) -> IngestResponse:
    """Store a batch of audit events exactly once each.

    Args:
        request: The incoming request, whose body is `{"events": [...]}`.
        response: The outgoing response, whose status drops to 422 when every event is invalid.
        principal: The caller, holding `events:write` and within its rate limit.
        store: The event store.

    Returns:
        One result per event: `created`, `duplicate`, `invalid` or `stream_busy`.

    Raises:
        HTTPException: 403 when the tenant was shredded.
    """
    raw_events = await _read_events(request)
    received_at = datetime.now(UTC)
    try:
        results = await run_in_threadpool(_ingest, raw_events, principal.tenant_id, store, received_at)
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED) from error
    if all(result.status == "invalid" for result in results):
        response.status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    return IngestResponse(results=results)
