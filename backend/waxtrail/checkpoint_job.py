"""The scheduled job that anchors every moved stream head in the Object Lock bucket.

EventBridge Scheduler runs `handler` every fifteen minutes. It walks the sparse `dirty`
index shard by shard and, for each stream whose head moved since its last checkpoint:

1. reads the head consistently and builds the checkpoint: the stream, its last sequence
   and hash, and when it was anchored;
2. seals it under the tenant's existing KEK, never creating one;
3. writes it to `checkpoints/<tenant>/<org>/<seq>-<hash>.json` in the bucket, only if no
   object holds that key yet, where compliance-mode Object Lock retention means nobody,
   the root user included, can change or delete it before retention ends;
4. deletes the stream's dirty mark, conditioned on the mark still naming that head.

A head that moved again in between keeps its dirty mark and is anchored on the next run.
A shredded tenant's mark is deleted, as there is nothing left to anchor. Any other failure
is logged and keeps its mark, and the run pages on past it, so failures never use up a
shard's budget. Each run logs its counts as CloudWatch embedded metrics.
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final
from urllib.parse import quote, unquote

import boto3
import rfc8785
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from webbpulse.dynamodb import ConditionFailed
from webbpulse.tenancy import OrgShredded

from waxtrail.db import DIRTY, DIRTY_SHARD, DIRTY_SHARDS, repository
from waxtrail.domains.events.store import DIRTY_PREFIX, DIRTY_SK, HEAD_SK, StreamHead, iso
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import TextIO

    from mypy_boto3_s3 import S3Client
    from webbpulse.dynamodb import Repository

    from waxtrail.sealing import SealingKeyring

CHECKPOINT_SCHEMA_VERSION: Final = 1
"""The version of the checkpoint body's shape."""

_LOG: Final = logging.getLogger(__name__)

MAX_HEADS_PER_SHARD: Final = 500
"""The most heads one run handles from one shard, failures not counted; the rest wait."""

METRIC_NAMESPACE: Final = "Waxtrail"
"""The CloudWatch namespace of the job's embedded metrics."""

FAILED_METRIC: Final = "CheckpointFailed"
"""The metric counting heads a run could not anchor; the alarm fires on any."""

MOVED_METRIC: Final = "CheckpointMoved"
"""The metric counting heads that moved again before their mark could be cleared."""


@dataclass(frozen=True, slots=True)
class CheckpointRun:
    """What one run did.

    Attributes:
        anchored: Heads checkpointed and marked clean.
        moved: Heads checkpointed that moved again before they could be marked clean.
        failed: Heads that could not be checkpointed, left dirty for the next run.
        shredded: Marks of shredded tenants, deleted unanchored.
    """

    anchored: int = 0
    moved: int = 0
    failed: int = 0
    shredded: int = 0


ALREADY_WRITTEN: Final = "PreconditionFailed"
"""The S3 error code for a conditional write onto a key that already holds an object."""

CHECKPOINT_PREFIX: Final = "checkpoints/"
"""The prefix every checkpoint object key starts with."""

HASH_HEX_LENGTH: Final = 64
"""The length of a head hash in hex."""


@dataclass(frozen=True, slots=True)
class CheckpointRef:
    """What a checkpoint's object key says it anchors.

    Attributes:
        tenant_id: The tenant.
        organization_id: The organization.
        head: The head it anchors.
    """

    tenant_id: str
    organization_id: str
    head: StreamHead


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
    return f"{CHECKPOINT_PREFIX}{tenant}/{organization}/{head.seq:020d}-{head.hash}.json"


def stream_prefix(tenant_id: str, organization_id: str) -> str:
    """Build the key prefix every checkpoint of one stream shares.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        `checkpoints/<tenant>/<org>/`, percent-encoded as `checkpoint_key` encodes it.
    """
    return f"{CHECKPOINT_PREFIX}{quote(tenant_id, safe='')}/{quote(organization_id, safe='')}/"


def parse_checkpoint_key(key: str) -> CheckpointRef:
    """Read the stream and head back out of a checkpoint's object key.

    Args:
        key: A key `checkpoint_key` built.

    Returns:
        The tenant, organization and head the key names.

    Raises:
        ValueError: When the key is not a checkpoint key.
    """
    tenant, _, rest = key.removeprefix(CHECKPOINT_PREFIX).partition("/")
    organization, _, name = rest.partition("/")
    seq, _, digest = name.removesuffix(".json").partition("-")
    if not seq.isdigit():
        msg = f"{key!r} is not a checkpoint key."
        raise ValueError(msg)
    head = StreamHead(seq=int(seq), hash=digest)
    ref = CheckpointRef(tenant_id=unquote(tenant), organization_id=unquote(organization), head=head)
    if len(digest) != HASH_HEX_LENGTH or checkpoint_key(ref.tenant_id, ref.organization_id, head) != key:
        msg = f"{key!r} is not a checkpoint key."
        raise ValueError(msg)
    return ref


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
        keyring: SealingKeyring,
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

        One stream's failure never stops the others: it is logged and counted.

        Returns:
            How many heads were anchored, moved again meanwhile, or failed.
        """
        anchored = 0
        moved = 0
        failed = 0
        shredded = 0
        for shard in range(DIRTY_SHARDS):
            handled = 0
            dirty = self._events.query_pages(Key(DIRTY_SHARD).eq(str(shard)), index_name=DIRTY)
            for key in self._events.iter_all(dirty, reason="bulk-edit"):
                if handled >= MAX_HEADS_PER_SHARD:
                    break
                mark = str(key["PK"])
                try:
                    outcome = self._checkpoint(mark)
                except OrgShredded:
                    self._events.delete({"PK": mark, "SK": DIRTY_SK})
                    shredded += 1
                    continue
                except Exception:  # noqa: BLE001
                    _LOG.exception("Checkpoint failed for %s; it stays dirty for the next run.", mark)
                    failed += 1
                    continue
                handled += 1
                anchored += outcome is True
                moved += outcome is False
        return CheckpointRun(anchored=anchored, moved=moved, failed=failed, shredded=shredded)

    def _checkpoint(self, mark: str) -> bool | None:
        """Checkpoint the stream one dirty mark names.

        Args:
            mark: The dirty mark's partition key, `D#<tenant>#<org>`.

        Returns:
            True when anchored and marked clean, False when it moved again first, None when
            the stream has no head.
        """
        stream = "S#" + mark.removeprefix(DIRTY_PREFIX)
        item = self._events.get({"PK": stream, "SK": HEAD_SK}, consistent=True)
        if item is None:
            return None
        return self._anchor(mark, item)

    def _anchor(self, mark: str, item: Mapping[str, object]) -> bool:
        """Write one head's checkpoint, then delete its dirty mark if the head has not moved.

        Args:
            mark: The dirty mark's partition key.
            item: The head item, read consistently.

        Returns:
            True when the mark was cleared, False when the head moved again first.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK; the job never creates one.
        """
        tenant_id = str(item["tenant_id"])
        organization_id = str(item["organization_id"])
        head = StreamHead(seq=int(str(item["seq"])), hash=str(item["hash"]))
        object_key = checkpoint_key(tenant_id, organization_id, head)
        body = checkpoint_body(tenant_id, organization_id, head, self._now())
        sealed = self._keyring.seal_object(tenant_id, body, object_key=object_key, create=False)
        try:
            self._s3.put_object(
                Bucket=self._bucket,
                Key=object_key,
                Body=sealed.body,
                Metadata=sealed.metadata(),
                ContentType="application/octet-stream",
                ChecksumAlgorithm="SHA256",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != ALREADY_WRITTEN:
                raise
        try:
            self._events.delete(
                {"PK": mark, "SK": DIRTY_SK}, condition=Attr("seq").eq(head.seq) & Attr("hash").eq(head.hash)
            )
        except ConditionFailed:
            return False
        return True


def emit_metrics(run: CheckpointRun, environment: str, *, stream: TextIO | None = None) -> None:
    """Log a run's failed and moved counts as one CloudWatch embedded-metric line.

    Only counts above zero are emitted, so a quiet environment publishes no data points
    and the alarm, which treats missing data as fine, costs nothing at rest.

    Args:
        run: The run's counts.
        environment: The `Environment` dimension.
        stream: Where to write the line; standard output, which Lambda ships to its log group, by default.
    """
    values = {FAILED_METRIC: run.failed, MOVED_METRIC: run.moved}
    emitted = {name: value for name, value in values.items() if value > 0}
    if not emitted:
        return
    line = {
        "_aws": {
            "Timestamp": int(datetime.now(UTC).timestamp() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": METRIC_NAMESPACE,
                    "Dimensions": [["Environment"]],
                    "Metrics": [{"Name": name, "Unit": "Count"} for name in emitted],
                }
            ],
        },
        "Environment": environment,
        **emitted,
    }
    target = sys.stdout if stream is None else stream
    target.write(json.dumps(line) + "\n")
    target.flush()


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
    emit_metrics(run, settings.environment)
    return {"anchored": run.anchored, "moved": run.moved, "failed": run.failed, "shredded": run.shredded}
