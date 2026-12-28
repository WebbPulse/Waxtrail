"""`/v1/verify-runs`: check an organization's whole hash chain on the record, and list past checks."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from webbpulse.messages import rate_limited
from webbpulse.ratelimit import RateLimiter, rate_limit_headers
from webbpulse.tenancy import OrgKeyMissing, OrgShredded

from waxtrail.db import repository
from waxtrail.domains.events.auth import Principal, require_read
from waxtrail.domains.events.router import event_store
from waxtrail.domains.events.store import EventStore  # noqa: TC001
from waxtrail.domains.events.verify import ChainVerifier  # noqa: TC001
from waxtrail.domains.events.verify_router import (
    TENANT_SHREDDED_VERIFY,
    BrokenLinkOut,
    CheckpointOut,
    broken_link_out,
    chain_verifier,
    checkpoint_out,
)
from waxtrail.domains.events.verify_runs import (
    NothingToVerifyError,
    RunMovedError,
    RunNotFoundError,
    RunStatus,
    RunUnrecordedError,
    VerifyRun,
    VerifyRuns,
)
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

RATE_LIMIT_NAMESPACE: Final = "verify-run"
"""The rate limiter namespace for started runs, counted per tenant."""

RUN_ID_PATTERN: Final = r"^[0-9A-HJKMNP-TV-Z]{26}$"
"""The shape of a run id, which is also what a listing cursor holds."""

DEFAULT_LIMIT: Final = 50
"""Runs on a page when the caller names no limit."""

MAX_LIMIT: Final = 200
"""The most runs one page may hold."""

NOTHING_TO_VERIFY: Final = "This organization has no events to verify."
"""The 404 detail for starting a run on an empty stream."""

NOT_FOUND: Final = "This key started no such verification run for this organization."
"""The 404 detail for continuing a run the caller did not start."""

RUN_MOVED: Final = "Another request is already continuing this verification run."
"""The 409 detail for two requests continuing one run."""

UNRECORDED: Final = "The result could not be recorded in the audit stream. Continue the run to try again."
"""The 503 detail when a run ended while the tenant's stream was contended."""

UNRECORDED_RETRY_SECONDS: Final = 1
"""The `Retry-After` sent with it."""

router = APIRouter(prefix="/v1", tags=["verify"])


class VerifyRunRequest(BaseModel):
    """Which organization to verify, and which run to continue.

    Attributes:
        organization_id: The organization to check.
        run_id: The run to continue. Leave it out to start one.
    """

    model_config = ConfigDict(extra="forbid")

    organization_id: str = Field(min_length=1, max_length=128, pattern=r"^[^#]+$")
    run_id: str | None = Field(default=None, pattern=RUN_ID_PATTERN)


class VerifyRunResponse(BaseModel):
    """One recorded check of an organization's whole chain.

    Attributes:
        run_id: The run's id. Send it to continue the run.
        organization_id: The organization.
        status: How the run stands.
        started_at: When the run started.
        updated_at: When its last page was checked.
        key_id: The id of the API key or workload identity that started it.
        to_seq: The last sequence checked so far.
        checked: How many events were checked so far.
        head_seq: Where the chain ended when the last page was checked.
        checkpoint: The newest stored checkpoint the chain was compared against, if there was one.
        broken_link: Where the chain is broken, when the run failed.
    """

    run_id: str
    organization_id: str
    status: RunStatus
    started_at: datetime
    updated_at: datetime
    key_id: str
    to_seq: int
    checked: int
    head_seq: int
    checkpoint: CheckpointOut | None = None
    broken_link: BrokenLinkOut | None = None


class VerifyRunPage(BaseModel):
    """One page of an organization's runs, newest first.

    Attributes:
        runs: The runs.
        next_cursor: Send this as `cursor` to read the next page. Null on the last page.
    """

    runs: list[VerifyRunResponse]
    next_cursor: str | None = None


def verify_runs(
    verifier: Annotated[ChainVerifier, Depends(chain_verifier)],
    events: Annotated[EventStore, Depends(event_store)],
) -> VerifyRuns:
    """Return the recorded runs, over whichever verifier and event store the app uses.

    Args:
        verifier: The chain verifier.
        events: The event store.

    Returns:
        The runs.
    """
    return VerifyRuns(repository(get_settings()), get_keyring(), verifier, events)


def verify_run_limiter() -> RateLimiter:
    """Return the limiter on started runs, a dependency tests can override.

    Returns:
        The limiter over the `rate-limits` table.
    """
    settings = get_settings()
    return RateLimiter(
        namespace=RATE_LIMIT_NAMESPACE,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
        on_error="closed",
    )


def _count_start(limiter: RateLimiter, tenant_id: str) -> None:
    """Count a started run against its tenant's limit, since each one leaves a permanent event.

    Args:
        limiter: The limiter.
        tenant_id: The tenant.

    Raises:
        HTTPException: 429 with `Retry-After` when the tenant is over its limit.
    """
    settings = get_settings()
    decision = limiter.check(
        tenant_id, limit=settings.verify_run_rate_limit, window_seconds=settings.verify_run_rate_window_seconds
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=rate_limited(retry_after=decision.reset_after),
            headers={
                **rate_limit_headers(decision, policy_name=RATE_LIMIT_NAMESPACE),
                "Retry-After": str(decision.reset_after),
            },
        )


def _response(run: VerifyRun) -> VerifyRunResponse:
    """Render a run.

    Args:
        run: The run.

    Returns:
        The response body.
    """
    return VerifyRunResponse(
        run_id=run.run_id,
        organization_id=run.organization_id,
        status=run.status,
        started_at=run.started_at,
        updated_at=run.updated_at,
        key_id=run.key_id,
        to_seq=run.to_seq,
        checked=run.checked,
        head_seq=run.head_seq,
        checkpoint=checkpoint_out(run.checkpoint),
        broken_link=broken_link_out(run.chain_break),
    )


@router.post(
    "/verify-runs",
    response_model_exclude_none=True,
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
        status.HTTP_404_NOT_FOUND: {"description": "There are no events to verify, or no such run."},
        status.HTTP_409_CONFLICT: {"description": "Another request is continuing the run."},
        status.HTTP_429_TOO_MANY_REQUESTS: {"description": "The tenant started too many runs."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The result could not be recorded yet."},
    },
)
def run_verification(
    request: VerifyRunRequest,
    principal: Annotated[Principal, Depends(require_read)],
    runs: Annotated[VerifyRuns, Depends(verify_runs)],
    limiter: Annotated[RateLimiter, Depends(verify_run_limiter)],
) -> VerifyRunResponse:
    """Start a recorded check of an organization's whole chain, or continue one.

    Each call verifies one page. While the answer's `status` is `unfinished`, call again with its
    `run_id`. A run that ends is recorded as an event in the tenant's own `waxtrail` stream.

    Args:
        request: The organization, and the run to continue if any.
        principal: The caller, holding `events:read`; its tenant is the only one verified.
        runs: The recorded runs.
        limiter: The limiter on started runs.

    Returns:
        Where the run stands.

    Raises:
        HTTPException: 403 for a shredded tenant, 404 for no events or no such run, 409 for a
            run continued twice at once, 429 for too many runs, 503 when the result could not
            be recorded.
    """
    try:
        if request.run_id is None:
            _count_start(limiter, principal.tenant_id)
            return _response(runs.start(principal, request.organization_id))
        return _response(runs.resume(principal, request.organization_id, request.run_id))
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_VERIFY) from error
    except NothingToVerifyError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOTHING_TO_VERIFY) from error
    except (RunNotFoundError, OrgKeyMissing) as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND) from error
    except RunMovedError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=RUN_MOVED) from error
    except RunUnrecordedError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNRECORDED,
            headers={"Retry-After": str(UNRECORDED_RETRY_SECONDS)},
        ) from error


@router.get(
    "/verify-runs",
    response_model_exclude_none=True,
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
    },
)
def list_verify_runs(
    *,
    principal: Annotated[Principal, Depends(require_read)],
    runs: Annotated[VerifyRuns, Depends(verify_runs)],
    organization_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[^#]+$")],
    cursor: Annotated[str | None, Query(pattern=RUN_ID_PATTERN)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> VerifyRunPage:
    """List an organization's recorded checks, newest first.

    Args:
        principal: The caller, holding `events:read`; its tenant is the only one listed.
        runs: The recorded runs.
        organization_id: The organization.
        cursor: The `next_cursor` of the previous page.
        limit: The most runs on the page.

    Returns:
        The page, with `next_cursor` when more follow.

    Raises:
        HTTPException: 403 when the tenant was shredded.
    """
    try:
        page = runs.page(principal.tenant_id, organization_id, limit=limit, cursor=cursor)
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_VERIFY) from error
    return VerifyRunPage(runs=[_response(run) for run in page.runs], next_cursor=page.next_cursor)
