"""Verifying one stream's hash chain over a range of sequences, read-only and a page at a time.

A verification reads the stream head, then walks at most `VERIFY_PAGE_EVENTS` events from
`from_seq`, opening each one's sealed fields, rebuilding its plaintext record (which also
checks its index attributes) and handing the records to `chain.verify`. The first event of
a page links to the stored hash of the event before it, which the previous page already
proved, so a range verified page by page is one unbroken chain. A page that reaches the head
must end exactly at it.

When a checkpoint bucket is configured, the nearest checkpoint inside the page, the one with
the highest sequence, must hold the hash the chain computes there, and a page that reaches
the head must find no checkpoint beyond it, which is what exposes a stream truncated or
rewritten below its head. Checkpoints are opened under the tenant's KEK, so one that was
forged or moved does not open.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol
from urllib.parse import quote

from boto3.dynamodb.conditions import Key
from webbpulse.tenancy import OrgKeyMissing
from webbpulse.tenancy.sealed import EnvelopeOpenFailed, InvalidEnvelope

from waxtrail.domains.events.chain import GENESIS_HASH, BrokenChainError, verify
from waxtrail.domains.events.store import (
    EVENT_PURPOSE,
    DerivedAttributeMismatchError,
    StreamHead,
    event_bindings,
    event_sk,
    open_record,
    read_head,
    stream_pk,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from mypy_boto3_s3 import S3Client
    from pydantic import JsonValue
    from webbpulse.dynamodb import Repository

    from waxtrail.sealing import SealingKeyring

VERIFY_PAGE_EVENTS: Final = 500
"""The most events one verification walks, so a long range stays inside the Lambda timeout."""

CHECKPOINT_NAME: Final = re.compile(r"^(?P<seq>\d{20})-(?P<hash>[0-9a-f]{64})\.json$")
"""A checkpoint object's name under its stream's prefix: `<seq, 20 digits>-<hash>.json`."""

UNOPENED_EVENT: Final = "the event's sealed fields do not open at this position"
MISMATCHED_INDEX: Final = "the event's index attributes do not match its hashed record"
MISSING_EVENT: Final = "the event this range links to is missing"
CHECKPOINT_MISMATCH: Final = "the chain does not match the checkpoint anchored at this sequence"
UNOPENED_CHECKPOINT: Final = "the checkpoint anchored at this sequence does not open"
CHECKPOINT_BEYOND_HEAD: Final = "a checkpoint is anchored beyond the stream head"


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """A stream head as anchored in the Object Lock bucket.

    Attributes:
        seq: The anchored sequence.
        hash: The anchored hash.
        anchored_at: When it was anchored.
    """

    seq: int
    hash: str
    anchored_at: str


class UnreadableCheckpointError(Exception):
    """A checkpoint object exists but does not open, or is not a checkpoint of its stream.

    Attributes:
        seq: The sequence its name claims.
    """

    def __init__(self, seq: int) -> None:
        """Record which checkpoint failed.

        Args:
            seq: The sequence its name claims.
        """
        super().__init__(f"checkpoint at seq {seq} does not open")
        self.seq = seq


class CheckpointSource(Protocol):
    """Where a stream's checkpoints are read from."""

    def nearest(self, tenant_id: str, organization_id: str, *, low: int, high: int) -> Checkpoint | None:
        """Find the checkpoint with the highest sequence from `low` to `high`, inclusive.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            low: The lowest sequence to consider.
            high: The highest sequence to consider.

        Returns:
            The checkpoint, or None when the range holds none.
        """
        ...

    def beyond(self, tenant_id: str, organization_id: str, seq: int) -> Checkpoint | None:
        """Find any checkpoint with a sequence above `seq`.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            seq: The sequence every checkpoint should be at or below.

        Returns:
            The lowest such checkpoint, or None.
        """
        ...


def checkpoint_prefix(tenant_id: str, organization_id: str) -> str:
    """Build the object key prefix every checkpoint of one stream sits under.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        `checkpoints/<tenant>/<org>/`, each part percent-encoded.
    """
    return f"checkpoints/{quote(tenant_id, safe='')}/{quote(organization_id, safe='')}/"


class S3Checkpoints:
    """Reads checkpoints from the Object Lock bucket, opening each under its tenant's KEK."""

    def __init__(self, s3: S3Client, bucket: str, keyring: SealingKeyring) -> None:
        """Bind the reader to its bucket.

        Args:
            s3: The S3 client.
            bucket: The checkpoint bucket.
            keyring: Opens checkpoint bodies.
        """
        self._s3 = s3
        self._bucket = bucket
        self._keyring = keyring

    def nearest(self, tenant_id: str, organization_id: str, *, low: int, high: int) -> Checkpoint | None:
        """Find the checkpoint with the highest sequence from `low` to `high`, inclusive.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            low: The lowest sequence to consider.
            high: The highest sequence to consider.

        Returns:
            The checkpoint, or None when the range holds none.

        Raises:
            UnreadableCheckpointError: When the nearest checkpoint does not open.
        """
        prefix = checkpoint_prefix(tenant_id, organization_id)
        found: tuple[int, str] | None = None
        for seq, key in self._names(prefix, start_after=f"{prefix}{low:020d}"):
            if seq > high:
                break
            found = (seq, key)
        return None if found is None else self._open(tenant_id, organization_id, *found)

    def beyond(self, tenant_id: str, organization_id: str, seq: int) -> Checkpoint | None:
        """Find any checkpoint with a sequence above `seq`.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            seq: The sequence every checkpoint should be at or below.

        Returns:
            The lowest such checkpoint, or None.

        Raises:
            UnreadableCheckpointError: When that checkpoint does not open.
        """
        prefix = checkpoint_prefix(tenant_id, organization_id)
        for found, key in self._names(prefix, start_after=f"{prefix}{seq:020d}."):
            return self._open(tenant_id, organization_id, found, key)
        return None

    def _names(self, prefix: str, *, start_after: str) -> Iterator[tuple[int, str]]:
        """List a stream's checkpoint objects in sequence order from a starting key.

        Args:
            prefix: The stream's checkpoint prefix.
            start_after: The key to list after.

        Yields:
            Each checkpoint's sequence and object key; names that are not checkpoints are skipped.
        """
        paginator = self._s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix, StartAfter=start_after):
            for entry in page.get("Contents", []):
                key = entry.get("Key", "")
                match = CHECKPOINT_NAME.match(key.removeprefix(prefix))
                if match is not None:
                    yield int(match["seq"]), key

    def _open(self, tenant_id: str, organization_id: str, seq: int, key: str) -> Checkpoint:
        """Read and open one checkpoint, checking that it anchors the stream it is filed under.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            seq: The sequence its name claims.
            key: Its object key.

        Returns:
            The checkpoint as its sealed body states it.

        Raises:
            UnreadableCheckpointError: When it does not open or names another stream.
        """
        stored = self._s3.get_object(Bucket=self._bucket, Key=key)
        try:
            opened: object = json.loads(
                self._keyring.open_object(tenant_id, stored["Body"].read(), stored["Metadata"], object_key=key)
            )
        except (OrgKeyMissing, EnvelopeOpenFailed, InvalidEnvelope, UnicodeDecodeError, ValueError) as error:
            raise UnreadableCheckpointError(seq) from error
        if not isinstance(opened, dict):
            raise UnreadableCheckpointError(seq)
        stated_seq = opened.get("seq")
        stated_hash = opened.get("hash")
        anchored_at = opened.get("anchored_at")
        if (
            opened.get("tenant_id") != tenant_id
            or opened.get("organization_id") != organization_id
            or not isinstance(stated_seq, int)
            or not isinstance(stated_hash, str)
            or not isinstance(anchored_at, str)
            or not key.endswith(f"/{stated_seq:020d}-{stated_hash}.json")
        ):
            raise UnreadableCheckpointError(seq)
        return Checkpoint(seq=stated_seq, hash=stated_hash, anchored_at=anchored_at)


@dataclass(frozen=True, slots=True)
class ChainBreak:
    """The first place a verified range is not intact.

    Attributes:
        seq: The sequence where it breaks.
        reason: What is wrong there.
        event_id: The id of the event stored at that sequence, when there is one.
        expected_hash: The hash that should be there, when a hash is what disagrees.
        actual_hash: The hash that is there, when a hash is what disagrees.
    """

    seq: int
    reason: str
    event_id: str | None = None
    expected_hash: str | None = None
    actual_hash: str | None = None


@dataclass(frozen=True, slots=True)
class CheckpointMatch:
    """The checkpoint a verification compared the chain against.

    Attributes:
        checkpoint: The checkpoint.
        matches: Whether the chain holds the checkpoint's hash at its sequence.
    """

    checkpoint: Checkpoint
    matches: bool


@dataclass(frozen=True, slots=True)
class Verification:
    """The outcome of verifying one page of a stream.

    Attributes:
        head: The stream head when the verification began.
        from_seq: The first sequence verified.
        to_seq: The last sequence verified, `from_seq - 1` when there was nothing to verify.
        checked: How many events were walked.
        chain_break: The first break found, or None when the range is intact.
        checkpoint: The checkpoint compared against, or None when there was none to compare.
        next_from_seq: Where the next page starts, or None when the requested range is done.
    """

    head: StreamHead
    from_seq: int
    to_seq: int
    checked: int
    chain_break: ChainBreak | None = None
    checkpoint: CheckpointMatch | None = None
    next_from_seq: int | None = None

    @property
    def ok(self) -> bool:
        """Whether the range is intact."""
        return self.chain_break is None


@dataclass(frozen=True, slots=True)
class _End:
    """Where a page must end."""

    seq: int
    hash: str


def _position(item: Mapping[str, object]) -> int:
    """Read the sequence an event item is stored at, from its sort key.

    Args:
        item: The stored event item.

    Returns:
        The sequence its `SK` names.
    """
    return int(str(item["SK"]).removeprefix("E#"))


def _event_id(item: Mapping[str, object] | None) -> str | None:
    """Read a stored event's id.

    Args:
        item: The stored event item, or None.

    Returns:
        The id, or None when there is no item or it carries none.
    """
    if item is None:
        return None
    value = item.get("id")
    return value if isinstance(value, str) else None


class ChainVerifier:
    """Verifies stream ranges against the event table and, when configured, the checkpoints."""

    def __init__(
        self,
        repository: Repository,
        keyring: SealingKeyring,
        checkpoints: CheckpointSource | None,
        *,
        page_size: int = VERIFY_PAGE_EVENTS,
    ) -> None:
        """Bind the verifier to its stores.

        Args:
            repository: The repository over the event table.
            keyring: Opens each event's sealed fields.
            checkpoints: Where checkpoints are read from, or None where none are kept.
            page_size: The most events one verification walks.
        """
        self._repo = repository
        self._keyring = keyring
        self._checkpoints = checkpoints
        self._page_size = page_size

    def verify(
        self, tenant_id: str, organization_id: str, *, from_seq: int = 1, to_seq: int | None = None
    ) -> Verification:
        """Verify one page of a stream, from `from_seq` up to `to_seq` or the head.

        Args:
            tenant_id: The tenant, from the caller's credential.
            organization_id: The organization whose stream is verified.
            from_seq: The first sequence to verify, from 1.
            to_seq: The last sequence to verify, or None for the head.

        Returns:
            The verification, with `next_from_seq` set when the range runs past one page.

        Raises:
            OrgShredded: When the tenant was shredded, so nothing of it can be opened.
        """
        head = read_head(self._repo, tenant_id, organization_id)
        last = head.seq if to_seq is None else min(to_seq, head.seq)
        end = min(last, from_seq + self._page_size - 1)
        reaches_head = end == head.seq or (to_seq is None and from_seq > head.seq)
        items: list[dict[str, object]] = []
        chain_break: ChainBreak | None = None
        if end >= from_seq:
            items, chain_break = self._walk(tenant_id, organization_id, head, from_seq, end)
        checkpoint: CheckpointMatch | None = None
        if chain_break is None and self._checkpoints is not None:
            checkpoint, chain_break = self._compare(tenant_id, organization_id, items, from_seq, end)
            if chain_break is None and reaches_head:
                chain_break = self._beyond(tenant_id, organization_id, head)
        verified_to = max(end, from_seq - 1)
        return Verification(
            head=head,
            from_seq=from_seq,
            to_seq=verified_to,
            checked=len(items),
            chain_break=chain_break,
            checkpoint=checkpoint,
            next_from_seq=end + 1 if chain_break is None and end < last else None,
        )

    def _walk(
        self, tenant_id: str, organization_id: str, head: StreamHead, from_seq: int, end: int
    ) -> tuple[list[dict[str, object]], ChainBreak | None]:
        """Read and verify the events from `from_seq` to `end`.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            head: The stream head.
            from_seq: The first sequence.
            end: The last sequence, at most the head's.

        Returns:
            The items read, and the first break among them or None.
        """
        pk = stream_pk(tenant_id, organization_id)
        start_hash = GENESIS_HASH
        if from_seq > 1:
            before = self._repo.get({"PK": pk, "SK": event_sk(from_seq - 1)}, consistent=True)
            stored = None if before is None else before.get("hash")
            if not isinstance(stored, str):
                return [], ChainBreak(seq=from_seq - 1, reason=MISSING_EVENT)
            start_hash = stored
        span = self._repo.query_pages(
            Key("PK").eq(pk) & Key("SK").between(event_sk(from_seq), event_sk(end)),
            consistent=True,
            page_size=self._page_size,
        )
        items = [dict(item) for item in self._repo.iter_all(span, reason="completeness-check")]
        open_sealed = self._keyring.opener(tenant_id, purpose=EVENT_PURPOSE)
        expected = head if end == head.seq else _End(seq=end, hash=self._last_hash(items, end))
        try:
            verify(
                self._records(pk, items, open_sealed), start_seq=from_seq, start_hash=start_hash, expected_head=expected
            )
        except BrokenChainError as broken:
            at = {_position(item): item for item in items}.get(broken.seq)
            return items, ChainBreak(
                seq=broken.seq,
                reason=broken.reason,
                event_id=_event_id(at),
                expected_hash=broken.expected_hash,
                actual_hash=broken.actual_hash,
            )
        return items, None

    @staticmethod
    def _last_hash(items: Sequence[Mapping[str, object]], end: int) -> str:
        """Read the stored hash of the event at `end`, the last of a page that stops short of the head.

        Args:
            items: The page's items in sequence order.
            end: The page's last sequence.

        Returns:
            The hash, or an empty string when no event is stored there, which no chain ends at.
        """
        if not items or _position(items[-1]) != end:
            return ""
        stored = items[-1].get("hash")
        return stored if isinstance(stored, str) else ""

    @staticmethod
    def _records(
        pk: str, items: Sequence[Mapping[str, object]], open_sealed: Callable[[str, Mapping[str, str]], bytes]
    ) -> Iterator[dict[str, JsonValue]]:
        """Open each item into its plaintext record, in order.

        Args:
            pk: The stream partition key.
            items: The stored items in sequence order.
            open_sealed: Opens one sealed value for the tenant.

        Yields:
            Each record, with its stored links.

        Raises:
            BrokenChainError: At the first item that does not open or whose index attributes
                disagree with its record.
        """
        for item in items:
            position = _position(item)
            try:
                plaintext = open_sealed(str(item.get("sealed", "")), event_bindings(pk, position))
            except (EnvelopeOpenFailed, InvalidEnvelope) as error:
                raise BrokenChainError(position, UNOPENED_EVENT) from error
            try:
                yield open_record(item, plaintext)
            except (DerivedAttributeMismatchError, TypeError, ValueError) as error:
                raise BrokenChainError(position, MISMATCHED_INDEX) from error

    def _compare(
        self,
        tenant_id: str,
        organization_id: str,
        items: Sequence[Mapping[str, object]],
        from_seq: int,
        end: int,
    ) -> tuple[CheckpointMatch | None, ChainBreak | None]:
        """Compare the verified page against the nearest checkpoint inside it.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            items: The page's verified items, whose stored hashes are the computed ones.
            from_seq: The page's first sequence.
            end: The page's last sequence.

        Returns:
            The comparison, or None when the page holds no checkpoint, and a break when it fails.
        """
        if self._checkpoints is None or end < from_seq:
            return None, None
        try:
            checkpoint = self._checkpoints.nearest(tenant_id, organization_id, low=from_seq, high=end)
        except UnreadableCheckpointError as error:
            return None, ChainBreak(seq=error.seq, reason=UNOPENED_CHECKPOINT)
        if checkpoint is None:
            return None, None
        at = {_position(item): item for item in items}.get(checkpoint.seq)
        stored = None if at is None else at.get("hash")
        actual = stored if isinstance(stored, str) else None
        if actual == checkpoint.hash:
            return CheckpointMatch(checkpoint=checkpoint, matches=True), None
        return CheckpointMatch(checkpoint=checkpoint, matches=False), ChainBreak(
            seq=checkpoint.seq,
            reason=CHECKPOINT_MISMATCH,
            event_id=_event_id(at),
            expected_hash=checkpoint.hash,
            actual_hash=actual,
        )

    def _beyond(self, tenant_id: str, organization_id: str, head: StreamHead) -> ChainBreak | None:
        """Look for a checkpoint above the head, which only a truncated or rewritten stream has.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            head: The stream head.

        Returns:
            A break at the first such checkpoint, or None.
        """
        if self._checkpoints is None:
            return None
        try:
            ahead = self._checkpoints.beyond(tenant_id, organization_id, head.seq)
        except UnreadableCheckpointError as error:
            return ChainBreak(seq=error.seq, reason=UNOPENED_CHECKPOINT)
        if ahead is None:
            return None
        return ChainBreak(seq=ahead.seq, reason=CHECKPOINT_BEYOND_HEAD, expected_hash=ahead.hash, actual_hash=head.hash)
