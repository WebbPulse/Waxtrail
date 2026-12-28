"""`/v1/exports`: start a bulk export of one organization's events and download the finished file."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Final, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel
from webbpulse.dynamodb import new_ulid
from webbpulse.messages import rate_limited
from webbpulse.ratelimit import RateLimiter, rate_limit_headers
from webbpulse.tenancy import OrgKeyMissing, OrgShredded

from waxtrail.domains.events.auth import Principal, require_read
from waxtrail.domains.events.query_router import TENANT_SHREDDED_QUERY
from waxtrail.domains.events.store import EVENT_PURPOSE
from waxtrail.domains.exports.store import ExportError, ExportJob, ExportRequest, ExportState, ExportStore
from waxtrail.sealing import SealingKeyring, get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

RATE_LIMIT_NAMESPACE: Final = "export"
"""The rate limiter namespace for started exports, counted per tenant."""

NOT_CONFIGURED: Final = "Exports are not configured in this environment."
"""The 503 detail when there is no exports bucket or worker."""

NOT_STARTED: Final = "The export could not be started. Try again."
"""The 503 detail when the worker could not be invoked."""

NOT_FOUND: Final = "No such export. Exports are deleted a day after they are made."
"""The 404 detail for an export the caller's tenant does not have."""

router = APIRouter(prefix="/v1", tags=["exports"])


class ExportResponse(BaseModel):
    """An export's state and, once it is complete, where to download it.

    Attributes:
        export_id: The export's id.
        status: How the export stands.
        created_at: When it was asked for.
        completed_at: When it finished.
        events: How many events the file holds.
        error: Why it failed.
        download_url: Where to download the file, once the export is complete. Anyone with the link
            can use it until it expires.
        download_expires_at: When the link stops working. Read the export again for a new one.
    """

    export_id: str
    status: ExportState
    created_at: datetime
    completed_at: datetime | None = None
    events: int | None = None
    error: ExportError | None = None
    download_url: str | None = None
    download_expires_at: datetime | None = None


class ExportDispatcher(Protocol):
    """Starts an export's worker."""

    def __call__(self, tenant_id: str, export_id: str) -> None:
        """Start the worker without waiting for it.

        Args:
            tenant_id: The tenant.
            export_id: The export.
        """
        ...


def s3_client() -> S3Client:
    """Build an S3 client that presigns Signature Version 4 URLs on the regional endpoint.

    Returns:
        The client.
    """
    region = get_settings().aws_region
    return boto3.client(
        "s3",
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def export_store() -> ExportStore:
    """Return the export store, a dependency tests can override.

    Returns:
        The store over the configured bucket.

    Raises:
        HTTPException: 503 when no exports bucket is configured.
    """
    bucket = get_settings().export_bucket
    if bucket is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED)
    return ExportStore(s3_client(), bucket)


def export_dispatcher() -> ExportDispatcher:
    """Return what starts the worker, a dependency tests can override.

    Returns:
        A dispatcher that invokes the export function asynchronously.

    Raises:
        HTTPException: 503 when no export function is configured.
    """
    settings = get_settings()
    function_name = settings.export_function_name
    if function_name is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED)
    client = boto3.client("lambda", region_name=settings.aws_region)

    def dispatch(tenant_id: str, export_id: str) -> None:
        """Invoke the export function without waiting for it.

        Args:
            tenant_id: The tenant.
            export_id: The export.
        """
        client.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps({"tenant_id": tenant_id, "export_id": export_id}).encode(),
        )

    return dispatch


def export_limiter() -> RateLimiter:
    """Return the export rate limiter, a dependency tests can override.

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


def unshredded_reader(
    principal: Annotated[Principal, Depends(require_read)],
    keyring: Annotated[SealingKeyring, Depends(get_keyring)],
) -> Principal:
    """Refuse a shredded tenant, so a file made before the shred can no longer be fetched.

    Args:
        principal: The caller, holding `events:read`.
        keyring: The tenant keyring.

    Returns:
        The same principal.

    Raises:
        HTTPException: 403 when the tenant was shredded.
    """
    try:
        keyring.opener(principal.tenant_id, purpose=EVENT_PURPOSE)
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_QUERY) from error
    except OrgKeyMissing:
        return principal
    return principal


def limited_exporter(
    principal: Annotated[Principal, Depends(unshredded_reader)],
    limiter: Annotated[RateLimiter, Depends(export_limiter)],
) -> Principal:
    """Count a started export against its tenant's limit.

    Args:
        principal: The caller.
        limiter: The export rate limiter.

    Returns:
        The same principal.

    Raises:
        HTTPException: 429 with `Retry-After` when the tenant is over its limit.
    """
    settings = get_settings()
    decision = limiter.check(
        principal.tenant_id,
        limit=settings.export_rate_limit,
        window_seconds=settings.export_rate_window_seconds,
    )
    if not decision.allowed:
        headers = rate_limit_headers(decision, policy_name=RATE_LIMIT_NAMESPACE)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=rate_limited(retry_after=decision.reset_after),
            headers={**headers, "Retry-After": str(decision.reset_after)},
        )
    return principal


@router.post(
    "/exports",
    status_code=status.HTTP_202_ACCEPTED,
    response_model_exclude_none=True,
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
        status.HTTP_429_TOO_MANY_REQUESTS: {"description": "The tenant started too many exports."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Exports are not configured, or the worker could not be started."
        },
    },
)
def create_export(
    request: ExportRequest,
    principal: Annotated[Principal, Depends(limited_exporter)],
    store: Annotated[ExportStore, Depends(export_store)],
    dispatch: Annotated[ExportDispatcher, Depends(export_dispatcher)],
) -> ExportResponse:
    """Start an export of one organization's events, newest first, narrowed by any of the filters.

    CSV values are written exactly as they were ingested. A spreadsheet can run a value that starts
    with `=`, `+`, `-` or `@` as a formula, so treat a CSV opened in one as untrusted input.

    Args:
        request: The filters and the file format.
        principal: The caller; its tenant is the only one read.
        store: The export store.
        dispatch: Starts the worker.

    Returns:
        The pending export, to poll at `GET /v1/exports/{export_id}`.

    Raises:
        HTTPException: 503 when the worker could not be started.
    """
    now = datetime.now(UTC)
    job = ExportJob(export_id=new_ulid(now), request=request, created_at=now)
    store.save(principal.tenant_id, job)
    try:
        dispatch(principal.tenant_id, job.export_id)
    except (BotoCoreError, ClientError) as error:
        store.save(principal.tenant_id, job.model_copy(update={"status": "failed", "error": "internal"}))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_STARTED) from error
    return ExportResponse(export_id=job.export_id, status=job.status, created_at=job.created_at)


@router.get(
    "/exports/{export_id}",
    response_model_exclude_none=True,
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
        status.HTTP_404_NOT_FOUND: {"description": "The caller's tenant has no such export."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Exports are not configured."},
    },
)
def get_export(
    export_id: Annotated[str, Path(pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")],
    principal: Annotated[Principal, Depends(unshredded_reader)],
    store: Annotated[ExportStore, Depends(export_store)],
) -> ExportResponse:
    """Read an export's state and, once it is complete, a short-lived download URL.

    Args:
        export_id: The export.
        principal: The caller; only its own tenant's exports are found.
        store: The export store.

    Returns:
        The export.

    Raises:
        HTTPException: 404 when the caller's tenant has no such export.
    """
    job = store.load(principal.tenant_id, export_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    response = ExportResponse(
        export_id=job.export_id,
        status=job.status,
        created_at=job.created_at,
        completed_at=job.completed_at,
        events=job.events,
        error=job.error,
    )
    if job.status == "complete":
        lifetime = get_settings().export_url_seconds
        response.download_expires_at = datetime.now(UTC) + timedelta(seconds=lifetime)
        response.download_url = store.download_url(principal.tenant_id, job, expires_in=lifetime)
    return response
