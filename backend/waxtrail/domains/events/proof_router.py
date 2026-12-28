"""`GET /v1/streams/{organization_id}/proof`: tie the caller's stream to a day's signed root.

The daily root job writes `roots/<date>/manifest.json` and the signed `roots/<date>/root.json`
to the checkpoint bucket. This route reads both, builds the stream's inclusion proof from the
manifest, and returns it with the signed statement and its signature, so a caller can check
the proof against the signed `root_hash` and the signature against the published key without
trusting this API.
"""

from __future__ import annotations

from datetime import date  # noqa: TC003
from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Final

import boto3
from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from webbpulse.messages import not_found, refusal

from waxtrail.domains.events.auth import Principal, require_read
from waxtrail.root_job import (
    NOT_FOUND,
    InclusionProof,
    RootManifest,
    RootSignature,
    RootStatement,
    SignedRoot,
    manifest_key,
    prove,
    root_key,
)
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

UNREADABLE: Final = NOT_FOUND | {"AccessDenied"}
"""The S3 error codes that mean a day has no readable root object.

The API role may `GetObject` under `roots/` but not list the bucket, so S3 answers a missing
key with `AccessDenied` rather than `NoSuchKey`.
"""

NO_PROOF: Final = not_found("a signed root for that day that covers this stream")
"""The 404 detail for a day with no signed root, a stream with no leaf, or a shredded tenant."""

router = APIRouter(prefix="/v1", tags=["proof"])


class ProofResponse(BaseModel):
    """A stream's inclusion proof, with the signed root it leads to.

    Attributes:
        organization_id: The organization.
        proof: The path from the organization's chain to the day's root.
        statement: The day's root, as it was signed.
        signature: The signature over the statement.
    """

    organization_id: str
    proof: InclusionProof
    statement: RootStatement
    signature: RootSignature


class DailyRoots:
    """Reads a day's manifest and signed root from the checkpoint bucket."""

    def __init__(self, s3: S3Client, bucket: str) -> None:
        """Bind the reader to a bucket.

        Args:
            s3: The S3 client.
            bucket: The checkpoint bucket.
        """
        self._s3 = s3
        self._bucket = bucket

    def read(self, day: date) -> tuple[RootManifest, SignedRoot] | None:
        """Read a day's manifest and signed root.

        The root is read first: it is written after the manifest, so a day whose run stopped
        between the two writes has no signed root and is not served.

        Args:
            day: The UTC day.

        Returns:
            The manifest and signed root, or None when the day has no signed root.
        """
        root = self._get(root_key(day))
        if root is None:
            return None
        manifest = self._get(manifest_key(day))
        if manifest is None:
            return None
        return RootManifest.model_validate_json(manifest), SignedRoot.model_validate_json(root)

    def _get(self, key: str) -> bytes | None:
        """Read an object.

        Args:
            key: The object key.

        Returns:
            The body, or None when no readable object holds the key.
        """
        try:
            return self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in UNREADABLE:
                return None
            raise


@lru_cache(maxsize=1)
def _s3_client(region: str | None) -> S3Client:
    """Return one S3 client per process.

    Args:
        region: The AWS region, or None for the default.

    Returns:
        The client.
    """
    return boto3.client("s3", region_name=region)


def daily_roots() -> DailyRoots:
    """Return the daily root reader, a dependency tests can override.

    Returns:
        A reader over the configured checkpoint bucket.

    Raises:
        HTTPException: 503 when no checkpoint bucket is configured.
    """
    settings = get_settings()
    if settings.checkpoint_bucket is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=refusal(503))
    return DailyRoots(_s3_client(settings.aws_region), settings.checkpoint_bucket)


@router.get(
    "/streams/{organization_id}/proof",
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks events:read."},
        status.HTTP_404_NOT_FOUND: {
            "description": "The day has no signed root, the stream has no leaf in it, or the tenant was shredded."
        },
    },
)
async def stream_proof(
    principal: Annotated[Principal, Depends(require_read)],
    roots: Annotated[DailyRoots, Depends(daily_roots)],
    organization_id: Annotated[str, Path(min_length=1, max_length=128, pattern=r"^[^#]+$")],
    day: Annotated[date, Query(alias="date")],
) -> ProofResponse:
    """Prove the caller's stream is in a day's signed Merkle root.

    Args:
        principal: The caller, holding `events:read`; only its own tenant's stream is proved.
        roots: The daily root reader.
        organization_id: The organization whose stream is proved.
        day: The UTC day of the root, `YYYY-MM-DD`.

    Returns:
        The inclusion proof, the signed root statement and its signature.

    Raises:
        HTTPException: 404 when the day has no signed root or the stream has no named leaf in it.
    """
    stored = await run_in_threadpool(roots.read, day)
    if stored is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_PROOF)
    manifest, signed = stored
    try:
        proof = prove(manifest, principal.tenant_id, organization_id)
    except LookupError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_PROOF) from error
    return ProofResponse(
        organization_id=organization_id, proof=proof, statement=signed.statement, signature=signed.signature
    )
