"""The scheduled job that anchors every moved stream head in the Object Lock bucket.

EventBridge Scheduler runs `handler` every fifteen minutes. It walks the sparse `dirty`
index shard by shard and, for each stream head that moved since its last checkpoint:

1. reads the head consistently and builds the checkpoint: the stream, its last sequence
   and hash, and when it was anchored;
2. seals it under the tenant's KEK, creating the KEK if the tenant has none yet;
3. writes it to `checkpoints/<tenant>/<org>/<seq>-<hash>.json` in the bucket, only if no
   object holds that key yet, where compliance-mode Object Lock retention means nobody,
   the root user included, can change or delete it before retention ends;
4. clears the head's dirty mark with a put conditioned on the head not having moved.

A head that moved again in between keeps its dirty mark and is anchored on the next run.
Nothing runs, and nothing is billed, while no stream moves.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final
from urllib.parse import quote

import boto3
import rfc8785
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from webbpulse.dynamodb import ConditionFailed

from waxtrail.db import DIRTY, DIRTY_SHARD, DIRTY_SHARDS, repository
from waxtrail.domains.events.store import HEAD_SK, StreamHead, head_item, iso
from waxtrail.keyring import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from mypy_boto3_s3 import S3Client
    from webbpulse.dynamodb import Repository

    from waxtrail.keyring import TenantKeyring

CHECKPOINT_SCHEMA_VERSION: Final = 1
"""The version of the checkpoint body's shape."""

MAX_HEADS_PER_SHARD: Final = 500
"""The most heads one run anchors from one shard; the rest wait for the next run."""


@dataclass(frozen=True, slots=True)
class CheckpointRun:
    """What one run did.

    Attributes:
        anchored: Heads checkpointed and marked clean.
        moved: Heads checkpointed that moved again before they could be marked clean.
    """

    anchored: int = 0
    moved: int = 0


ALREADY_WRITTEN: Final = "PreconditionFailed"
"""The S3 error code for a conditional write onto a key that already holds an object."""


def checkpoint_key(tenant_id: str, organization_id: str, head: StreamHead) -> str:
    """Build a checkpoint's object key, distinct for every stream and every head it anchors.

    Tenant and organization are percent-encoded, so an id holding a slash cannot make two
    streams share a prefix, and the head's hash is part of the key, so two different heads
    at one sequence never share an object.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        head: The head the checkpoint anchors.

    Returns:
        `checkpoints/<tenant>/<org>/<seq, 20 digits>-<hash>.json`.
    """
    tenant = quote(tenant_id, safe="")
    organization = quote(organization_id, safe="")
    return f"checkpoints/{tenant}/{organization}/{head.seq:020d}-{head.hash}.json"


def checkpoint_body(tenant_id: str, organization_id: str, head: StreamHead, anchored_at: datetime) -> bytes:
    """Serialise a checkpoint as canonical JSON.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        head: The head being anchored.
        anchored_at: When it is anchored.

    Returns:
        The RFC 8785 canonical JSON body, before sealing.
    """
    return rfc8785.dumps(
        {
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "tenant_id": tenant_id,
            "organization_id": organization_id,
            "seq": head.seq,
            "hash": head.hash,
            "anchored_at": iso(anchored_at),
        }
    )


class Checkpointer:
    """Anchors dirty stream heads in one Object Lock bucket."""

    def __init__(
        self,
        events: Repository,
        keyring: TenantKeyring,
        s3: S3Client,
        *,
        bucket: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Bind the job to its table, keyring and bucket.

        Args:
            events: The repository over the event table.
            keyring: Seals each checkpoint under its tenant's KEK.
            s3: The S3 client.
            bucket: The Object Lock bucket.
            now: The wall clock.
        """
        self._events = events
        self._keyring = keyring
        self._s3 = s3
        self._bucket = bucket
        self._now = now

    def run(self) -> CheckpointRun:
        """Anchor every dirty stream head once.

        Returns:
            How many heads were anchored, and how many moved again meanwhile.
        """
        anchored = 0
        moved = 0
        for shard in range(DIRTY_SHARDS):
            keys = list(
                self._events.iter_query(
                    Key(DIRTY_SHARD).eq(str(shard)), index_name=DIRTY, max_items=MAX_HEADS_PER_SHARD
                )
            )
            for key in keys:
                item = self._events.get({"PK": key["PK"], "SK": HEAD_SK}, consistent=True)
                if item is None or DIRTY_SHARD not in item:
                    continue
                if self._anchor(item):
                    anchored += 1
                else:
                    moved += 1
        return CheckpointRun(anchored=anchored, moved=moved)

    def _anchor(self, item: Mapping[str, object]) -> bool:
        """Write one head's checkpoint, then mark the head clean if it has not moved.

        Args:
            item: The dirty head item, read consistently.

        Returns:
            True when the head was marked clean, False when it moved again first.
        """
        tenant_id = str(item["tenant_id"])
        organization_id = str(item["organization_id"])
        head = StreamHead(seq=int(str(item["seq"])), hash=str(item["hash"]))
        object_key = checkpoint_key(tenant_id, organization_id, head)
        body = checkpoint_body(tenant_id, organization_id, head, self._now())
        try:
            self._s3.put_object(
                Bucket=self._bucket,
                Key=object_key,
                Body=self._keyring.seal_object(tenant_id, body, object_key=object_key),
                ContentType="application/octet-stream",
                ChecksumAlgorithm="SHA256",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != ALREADY_WRITTEN:
                raise
        clean = head_item(tenant_id, organization_id, head, str(item["updated_at"]))
        try:
            self._events.put(clean, condition=Attr("seq").eq(head.seq) & Attr("hash").eq(head.hash))
        except ConditionFailed:
            return False
        return True


def handler(event: Mapping[str, object], context: object) -> dict[str, int]:
    """Run one checkpoint pass, as the scheduled Lambda entrypoint.

    Args:
        event: The scheduler's payload, unused.
        context: The Lambda context, unused.

    Returns:
        The run's counts, which land in the function's logs.

    Raises:
        RuntimeError: When no checkpoint bucket is configured.
    """
    _ = (event, context)
    settings = get_settings()
    if settings.checkpoint_bucket is None:
        msg = "CHECKPOINT_BUCKET must be set for the checkpoint job."
        raise RuntimeError(msg)
    run = Checkpointer(
        repository(settings),
        get_keyring(),
        boto3.client("s3", region_name=settings.aws_region),
        bucket=settings.checkpoint_bucket,
    ).run()
    return {"anchored": run.anchored, "moved": run.moved}
