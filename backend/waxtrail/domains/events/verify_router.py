"""`GET /v1/verify`: prove one stream's hash chain intact over a range of sequences.

The range is in stream sequences, not time: the chain is ordered by sequence, and a time
range maps onto it only loosely, since concurrent writers can store a later-received event
first. A query result carries each event's `seq`, so a time range is verified by verifying
the sequences its events span. A long range is verified a page at a time, following
`next_from_seq`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Annotated

import boto3
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.events.auth import Principal, require_read
from waxtrail.domains.events.verify import ChainBreak, ChainVerifier, CheckpointMatch, S3Checkpoints, Verification
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

TENANT_SHREDDED_VERIFY = "This tenant's data was shredded, so its chain can no longer be verified."
"""The 403 detail for verifying a shredded tenant."""

router = APIRouter(prefix="/v1", tags=["verify"])


class HeadOut(BaseModel):
    """Where the stream ended when verification began.

    Attributes:
        seq: The last event's sequence.
        hash: The last event's hash.
    """

    seq: int
    hash: str


class CheckpointOut(BaseModel):
    """The checkpoint the chain was compared against.

    Attributes:
        seq: The sequence the checkpoint recorded.
        hash: The hash it recorded.
        anchored_at: When it was recorded.
        matches: Whether the chain still has that hash there.
    """

    seq: int
    hash: str
    anchored_at: str
    matches: bool


class BrokenLinkOut(BaseModel):
    """The first place the range is not intact.

    Attributes:
        seq: The sequence of the first event that is not intact.
        reason: What is wrong there.
        event_id: The event's id, when it could be read.
        expected_hash: The hash that should be there.
        actual_hash: The hash that is there.
    """

    seq: int
    reason: str
    event_id: str | None = None
    expected_hash: str | None = None
    actual_hash: str | None = None


class VerifyResponse(BaseModel):
    """The outcome of verifying one page of a stream.

    Attributes:
        ok: Whether every event checked was intact.
        organization_id: The organization.
        head: Where the chain ended when the check began.
        from_seq: The first sequence checked.
        to_seq: The last sequence checked.
        checked: How many events were checked.
        checkpoint: The stored checkpoint the chain was compared against, if there was one.
        broken_link: Where the chain is broken, when `ok` is false.
        next_from_seq: Send this as `from_seq` to check the next page. Absent when the check is
            done.
    """

    ok: bool
    organization_id: str
    head: HeadOut
    from_seq: int
    to_seq: int
    checked: int
    checkpoint: CheckpointOut | None = None
    broken_link: BrokenLinkOut | None = None
    next_from_seq: int | None = None


@lru_cache(maxsize=1)
def _s3_client(region: str | None) -> S3Client:
    """Return one S3 client per process.

    Args:
        region: The AWS region, or None for the default.

    Returns:
        The client.
    """
    return boto3.client("s3", region_name=region)


def chain_verifier() -> ChainVerifier:
    """Return the chain verifier, a dependency tests can override.

    Returns:
        A verifier over the event table, reading checkpoints when a bucket is configured.
    """
    settings = get_settings()
    keyring = get_keyring()
    checkpoints = (
        None
        if settings.checkpoint_bucket is None
        else S3Checkpoints(_s3_client(settings.aws_region), settings.checkpoint_bucket, keyring)
    )
    return ChainVerifier(repository(settings), keyring, checkpoints)


def checkpoint_out(match: CheckpointMatch | None) -> CheckpointOut | None:
    """Render the checkpoint a chain was compared against.

    Args:
        match: The comparison, or None when there was none.

    Returns:
        The rendered checkpoint, or None.
    """
    if match is None:
        return None
    return CheckpointOut(
        seq=match.checkpoint.seq,
        hash=match.checkpoint.hash,
        anchored_at=match.checkpoint.anchored_at,
        matches=match.matches,
    )


def broken_link_out(broken: ChainBreak | None) -> BrokenLinkOut | None:
    """Render where a chain broke.

    Args:
        broken: The break, or None for an intact chain.

    Returns:
        The rendered break, or None.
    """
    if broken is None:
        return None
    return BrokenLinkOut(
        seq=broken.seq,
        reason=broken.reason,
        event_id=broken.event_id,
        expected_hash=broken.expected_hash,
        actual_hash=broken.actual_hash,
    )


def _response(organization_id: str, verification: Verification) -> VerifyResponse:
    """Render a verification.

    Args:
        organization_id: The verified organization.
        verification: The outcome.

    Returns:
        The response body.
    """
    return VerifyResponse(
        ok=verification.ok,
        organization_id=organization_id,
        head=HeadOut(seq=verification.head.seq, hash=verification.head.hash),
        from_seq=verification.from_seq,
        to_seq=verification.to_seq,
        checked=verification.checked,
        checkpoint=checkpoint_out(verification.checkpoint),
        broken_link=broken_link_out(verification.chain_break),
        next_from_seq=verification.next_from_seq,
    )


@router.get(
    "/verify",
    response_model_exclude_none=True,
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read, or the tenant was shredded."},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "The range is empty or malformed."},
    },
)
async def verify_chain(
    principal: Annotated[Principal, Depends(require_read)],
    verifier: Annotated[ChainVerifier, Depends(chain_verifier)],
    organization_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[^#]+$")],
    from_seq: Annotated[int, Query(ge=1)] = 1,
    to_seq: Annotated[int | None, Query(ge=1)] = None,
) -> VerifyResponse:
    """Verify one organization's chain from `from_seq` to `to_seq`, or to the head.

    Args:
        principal: The caller, holding `events:read`; its tenant is the only one verified.
        verifier: The chain verifier.
        organization_id: The organization whose stream is verified.
        from_seq: The first sequence to verify.
        to_seq: The last sequence to verify, or omitted for the head.

    Returns:
        `ok` with what was checked, or the first broken link, and where the next page starts.

    Raises:
        HTTPException: 422 when `to_seq` is below `from_seq`, 403 when the tenant was shredded.
    """
    if to_seq is not None and to_seq < from_seq:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="to_seq must not be below from_seq."
        )
    try:
        verification = await run_in_threadpool(
            verifier.verify, principal.tenant_id, organization_id, from_seq=from_seq, to_seq=to_seq
        )
    except OrgShredded as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED_VERIFY) from error
    return _response(organization_id, verification)
