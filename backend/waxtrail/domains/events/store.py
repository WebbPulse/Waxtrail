"""Exactly-once event storage on the single table, one stream at a time.

A stream is one `(tenant, organization)` pair. Its events are appended in request order
under a per-stream sequence held on the stream head item, in chunks of `CHUNK_SIZE`, each
chunk one `TransactWriteItems`: a conditional put per event, a conditional put per
idempotency marker, a conditional put of the head and a put of the stream's dirty mark.
The transaction carries a `ClientRequestToken` derived from the head it builds on and its
events' ids, and a retry onto the same head resends the identical transaction, so a commit
whose response was lost is never applied twice. A marker that already exists turns
its event into a duplicate of the stored one; a head that moved under us is a concurrent
writer, retried with jittered backoff and then reported as `stream_busy`.

Each event is linked into its stream's hash chain (`chain`): it stores the head's hash as
`prev_hash` and its own `hash`, and the head moves to the last event's sequence and hash in
the same transaction, so the chain stays linear however many writers race. The head is
replaced with a conditional put rather than updated, which keeps UpdateItem and DeleteItem
out of the writer role entirely.

The sensitive fields (`actor.ip`, `context`, `payload`, `before`, `after`, `reason`) are
sealed together into one `sealed` attribute under the tenant's KEK, bound to the event's
stream and sequence. The hash covers their plaintext, so a shredded tenant's chain can no
longer be verified, which is the point of a shred.

A head that moves gets a dirty mark, its own item in the sparse `dirty` index, holding
the head's sequence and hash, until the checkpoint job anchors it and deletes the mark.
Keeping the mark off the head means the checkpoint role only ever deletes `D#` items and
never writes a head, an event or an idempotency marker.

| Item | PK | SK |
|---|---|---|
| Event | `S#<tenant>#<org>` | `E#<seq, 20 digits>` |
| Stream head | `S#<tenant>#<org>` | `HEAD` |
| Dirty mark | `D#<tenant>#<org>` | `D` |
| Idempotency marker | `I#<tenant>#<org>#<key>` | `I` |
| Recorded filter value (`facets`) | `F#<tenant>#<org>` | `A#<action>` or `T#<target type>` |
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Literal

import rfc8785
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import TransactionCanceled, new_ulid

from waxtrail.db import (
    ACTION_PK,
    ACTOR_PK,
    CORRELATION_PK,
    CORRELATION_SK,
    DIRTY,
    DIRTY_SHARD,
    DIRTY_SHARDS,
    DIRTY_SINCE,
    EVENT_TIME,
    ORGANIZATION_PK,
    TARGET_PK,
    TTL_ATTRIBUTE,
)
from waxtrail.domains.events.chain import GENESIS_HASH, HASHED_FIELDS, link
from waxtrail.domains.events.facets import FacetRecorder
from waxtrail.domains.events.organizations import organization_item
from waxtrail.domains.events.schema import SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pydantic import JsonValue
    from webbpulse.dynamodb import Item, Repository

    from waxtrail.domains.events.facets import FacetKey
    from waxtrail.domains.events.schema import ValidatedEvent
    from waxtrail.sealing import SealingKeyring

CHUNK_SIZE: Final = 45
"""Events per transaction: two actions each plus the head, the dirty mark and the listing stay under DynamoDB's 100."""

MAX_HEAD_ATTEMPTS: Final = 5
"""How many times a chunk is tried against a moving stream head before it is `stream_busy`."""

BACKOFF_BASE_SECONDS: Final = 0.02
"""The first backoff ceiling after a lost head race; each attempt doubles it."""

IDEMPOTENCY_WINDOW: Final = timedelta(days=7)
"""How long an idempotency key suppresses a replay."""

HEAD_SK: Final = "HEAD"
MARKER_SK: Final = "I"
DIRTY_SK: Final = "D"

LISTED: Final = "listed"
"""Set on a head whose organization is in its tenant's listing; absent on heads older than the listing."""

DIRTY_PREFIX: Final = "D#"
"""The partition-key prefix of every dirty mark, and the only one the checkpoint role may delete."""

REQUEST_TOKEN_LENGTH: Final = 36
"""The longest `ClientRequestToken` DynamoDB accepts."""

CONTENDED_REASONS: Final = frozenset(
    {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded", "RequestLimitExceeded"}
)
"""Cancellation reasons that mean another writer or the table's capacity got in the way."""

CONTENDED_ERRORS: Final = frozenset(
    {
        "TransactionInProgressException",
        "ThrottlingException",
        "ProvisionedThroughputExceededException",
        "RequestLimitExceeded",
        "InternalServerError",
    }
)
"""Error codes for a whole transaction refused for contention or capacity, worth retrying."""

_LOG: Final = logging.getLogger(__name__)

EVENT_PURPOSE: Final = "event"
"""The sealing purpose of an event's sensitive fields."""

SEALED_FIELDS: Final = ("context", "payload", "before", "after", "reason")
"""The top-level event fields stored only inside `sealed`, alongside `SEALED_PATHS`."""

SEALED_PATHS: Final[tuple[tuple[tuple[str, ...], str], ...]] = (
    (("actor", "ip"), "actor_ip"),
    (("actor", "name"), "actor_name"),
    (("actor", "source"), "actor_source"),
    (("actor", "on_behalf_of", "name"), "on_behalf_of_name"),
    (("target", "label"), "target_label"),
)
"""Free-text fields nested in plaintext objects that are stored only inside `sealed`, by the
name each takes there. Everything else in `actor` and `target` is an id, a kind or a code."""

WriteStatus = Literal["created", "duplicate", "stream_busy"]


@dataclass(frozen=True, slots=True)
class WriteResult:
    """What happened to one event.

    Attributes:
        status: `created`, `duplicate` of an already stored event, or `stream_busy`.
        id: The stored event's id, None when busy.
        seq: The stored event's stream sequence, None when busy.
        hash: The stored event's chain hash, None when busy.
    """

    status: WriteStatus
    id: str | None = None
    seq: int | None = None
    hash: str | None = None


BUSY: Final = WriteResult(status="stream_busy")


@dataclass(frozen=True, slots=True)
class StreamHead:
    """Where a stream's chain ends.

    Attributes:
        seq: The last stored sequence, zero for a new stream.
        hash: The last stored event's hash, `GENESIS_HASH` for a new stream.
        dirty_since: When the head first moved after its last checkpoint, or None.
        listed: Whether the stream's organization is already in its tenant's listing.
    """

    seq: int
    hash: str
    dirty_since: str | None = None
    listed: bool = False


NEW_STREAM: Final = StreamHead(seq=0, hash=GENESIS_HASH)


class DerivedAttributeMismatchError(ValueError):
    """A stored event's index attribute disagrees with the hashed record it was derived from."""


@dataclass(frozen=True, slots=True)
class _Prepared:
    """One chunk's transaction, built once per head so a retry resends it unchanged."""

    actions: list[dict[str, object]]
    roles: list[_Pending | None]
    hashes: list[str]
    token: str


@dataclass(frozen=True, slots=True)
class _Pending:
    """One event waiting to be written, with its id fixed across retries."""

    index: int
    event: ValidatedEvent
    id: str


def stream_pk(tenant_id: str, organization_id: str) -> str:
    """Build the partition key shared by a stream's events and head.

    Args:
        tenant_id: The tenant the API key belongs to.
        organization_id: The tenant-chosen organization.

    Returns:
        The stream partition key.
    """
    return f"S#{tenant_id}#{organization_id}"


def event_sk(seq: int) -> str:
    """Build an event's sort key, zero padded so string order is sequence order.

    Args:
        seq: The event's sequence within its stream.

    Returns:
        The event sort key.
    """
    return f"E#{seq:020d}"


def dirty_pk(tenant_id: str, organization_id: str) -> str:
    """Build the partition key of a stream's dirty mark.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        The dirty mark partition key.
    """
    return f"{DIRTY_PREFIX}{tenant_id}#{organization_id}"


def request_token(head: StreamHead, event_ids: Sequence[str]) -> str:
    """Derive a chunk's `ClientRequestToken` from the head it builds on and its events' ids.

    Args:
        head: The head the chunk is chained onto.
        event_ids: The chunk's event ids, in order.

    Returns:
        A token DynamoDB accepts, the same for every send of the same chunk onto the same head.
    """
    digest = hashlib.sha256(f"{head.seq}:{','.join(event_ids)}".encode()).hexdigest()
    return digest[:REQUEST_TOKEN_LENGTH]


def marker_pk(tenant_id: str, organization_id: str, idempotency_key: str) -> str:
    """Build an idempotency marker's partition key.

    Args:
        tenant_id: The tenant the API key belongs to.
        organization_id: The tenant-chosen organization.
        idempotency_key: The producer's idempotency key.

    Returns:
        The marker partition key.
    """
    return f"I#{tenant_id}#{organization_id}#{idempotency_key}"


def iso(moment: datetime) -> str:
    """Render a moment as UTC ISO 8601 with microseconds and a `Z` suffix.

    Args:
        moment: An aware datetime.

    Returns:
        The rendered timestamp.
    """
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _contended(cancelled: TransactionCanceled) -> bool:
    """Tell whether a cancelled transaction lost to a concurrent writer or to capacity.

    Args:
        cancelled: The cancellation, with one reason per action.

    Returns:
        True when retrying the chunk against a fresh head can succeed.
    """
    return cancelled.conditional_check_failed or any(
        reason.get("Code") in CONTENDED_REASONS for reason in cancelled.reasons
    )


def _error_code(error: ClientError) -> str:
    """Read a botocore client error's code.

    Args:
        error: The error.

    Returns:
        The code, empty when the response carries none.
    """
    return str(error.response.get("Error", {}).get("Code", ""))


def _failure_summary(error: Exception) -> str:
    """Describe a failed chunk write by its codes alone, never its items.

    Args:
        error: What the write raised.

    Returns:
        The exception type and its DynamoDB codes.
    """
    if isinstance(error, TransactionCanceled):
        codes = ",".join(str(reason.get("Code", "")) for reason in error.reasons)
        return f"{type(error).__name__}[{codes}]"
    if isinstance(error, ClientError):
        return f"{type(error).__name__}[{_error_code(error)}]"
    return type(error).__name__


def dirty_shard(pk: str) -> str:
    """Pick a stream's `dirty` index partition, stable for the stream.

    Args:
        pk: The stream partition key.

    Returns:
        A shard number from 0 to `DIRTY_SHARDS - 1`, as a string.
    """
    return str(hashlib.sha256(pk.encode()).digest()[0] % DIRTY_SHARDS)


def head_item(tenant_id: str, organization_id: str, head: StreamHead, updated_at: str) -> Item:
    """Build a stream head item.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        head: The head's sequence and hash.
        updated_at: When the head last moved.

    Returns:
        The item.
    """
    return {
        "PK": stream_pk(tenant_id, organization_id),
        "SK": HEAD_SK,
        "seq": head.seq,
        "hash": head.hash,
        "tenant_id": tenant_id,
        "organization_id": organization_id,
        "updated_at": updated_at,
        LISTED: head.listed,
    }


def dirty_item(tenant_id: str, organization_id: str, head: StreamHead, dirty_since: str) -> Item:
    """Build a stream's dirty mark, which lists the head in the sparse `dirty` index.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        head: The head awaiting a checkpoint.
        dirty_since: When the head first moved after its last checkpoint.

    Returns:
        The item, carrying the head's sequence and hash so clearing it can be conditioned on them.
    """
    return {
        "PK": dirty_pk(tenant_id, organization_id),
        "SK": DIRTY_SK,
        DIRTY_SHARD: dirty_shard(stream_pk(tenant_id, organization_id)),
        DIRTY_SINCE: dirty_since,
        "seq": head.seq,
        "hash": head.hash,
        "tenant_id": tenant_id,
        "organization_id": organization_id,
    }


def clear_dirty_marks(repository: Repository, tenant_id: str) -> int:
    """Delete every dirty mark a tenant holds, such as after it is shredded.

    Args:
        repository: The repository over the event table.
        tenant_id: The tenant.

    Returns:
        How many marks were deleted.
    """
    prefix = f"{DIRTY_PREFIX}{tenant_id}#"
    cleared = 0
    for shard in range(DIRTY_SHARDS):
        dirty = repository.query_pages(Key(DIRTY_SHARD).eq(str(shard)), index_name=DIRTY)
        for key in repository.iter_all(dirty, reason="cleanup-sweep"):
            if str(key["PK"]).startswith(prefix):
                repository.delete({"PK": key["PK"], "SK": key["SK"]})
                cleared += 1
    return cleared


def head_condition(head: StreamHead) -> object:
    """Build the condition that a stream head is still exactly `head`.

    Args:
        head: The head as last read.

    Returns:
        A condition for a put of the head item.
    """
    if head.seq == 0:
        return Attr("PK").not_exists()
    return Attr("seq").eq(head.seq) & Attr("hash").eq(head.hash)


def _jitter(attempt: int) -> float:
    """Pick a full-jitter backoff for one retry.

    Args:
        attempt: How many head races this chunk has lost so far, from 1.

    Returns:
        A pause in seconds between zero and the attempt's ceiling.
    """
    ceiling_ms = int(BACKOFF_BASE_SECONDS * 1000 * 2 ** (attempt - 1))
    return secrets.randbelow(ceiling_ms + 1) / 1000


class EventStore:
    """Appends validated events to their streams with exactly-once semantics."""

    def __init__(
        self,
        repository: Repository,
        keyring: SealingKeyring,
        *,
        sleep: Callable[[float], None] = time.sleep,
        remembered: set[FacetKey] | None = None,
    ) -> None:
        """Bind the store to the event table and the tenant keyring.

        Args:
            repository: The repository over the single event table.
            keyring: Seals each event's sensitive fields under its tenant's KEK.
            sleep: How to pause between head retries, replaceable in tests.
            remembered: The filter values already known to be recorded, or None to start from none.
        """
        self._repo = repository
        self._keyring = keyring
        self._sleep = sleep
        self._facets = FacetRecorder(repository, set() if remembered is None else remembered)

    def append_batch(
        self,
        tenant_id: str,
        events: Sequence[tuple[int, ValidatedEvent]],
        *,
        received_at: datetime,
    ) -> dict[int, WriteResult]:
        """Store a batch's valid events, grouped by stream and in request order within each.

        Args:
            tenant_id: The tenant the API key belongs to; never taken from the body.
            events: Each valid event with its index in the request.
            received_at: When the batch arrived.

        Returns:
            The outcome of every given event, by request index.
        """
        streams: dict[str, list[tuple[int, ValidatedEvent]]] = {}
        for index, validated in events:
            streams.setdefault(validated.event.organization_id, []).append((index, validated))
        results: dict[int, WriteResult] = {}
        for organization_id, stream_events in streams.items():
            results.update(self._append_stream(tenant_id, organization_id, stream_events, received_at))
        return results

    def _append_stream(
        self,
        tenant_id: str,
        organization_id: str,
        events: Sequence[tuple[int, ValidatedEvent]],
        received_at: datetime,
    ) -> dict[int, WriteResult]:
        """Append one stream's events, resolving keys repeated inside the request to their first use.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            events: The stream's events in request order.
            received_at: When the batch arrived.

        Returns:
            The outcome of every given event, by request index.
        """
        first_use: dict[str, int] = {}
        repeats: dict[int, int] = {}
        pending: list[_Pending] = []
        for index, validated in events:
            key = validated.event.idempotency_key
            if key is not None and key in first_use:
                repeats[index] = first_use[key]
                continue
            if key is not None:
                first_use[key] = index
            pending.append(_Pending(index=index, event=validated, id=new_ulid(received_at)))

        results: dict[int, WriteResult] = {}
        for start in range(0, len(pending), CHUNK_SIZE):
            chunk = pending[start : start + CHUNK_SIZE]
            try:
                chunk_results = self._write_chunk(tenant_id, organization_id, chunk, received_at)
            except (TransactionCanceled, ClientError, BotoCoreError) as error:
                _LOG.warning("Chunk write failed, reporting stream_busy: %s", _failure_summary(error))
                chunk_results = {item.index: BUSY for item in chunk}
            results.update(chunk_results)
            if any(result.status == "stream_busy" for result in chunk_results.values()):
                results.update({item.index: BUSY for item in pending[start + CHUNK_SIZE :]})
                break
        for index, original in repeats.items():
            stored = results[original]
            results[index] = (
                stored
                if stored.status == "stream_busy"
                else WriteResult("duplicate", stored.id, stored.seq, stored.hash)
            )
        return results

    def _write_chunk(
        self,
        tenant_id: str,
        organization_id: str,
        chunk: Sequence[_Pending],
        received_at: datetime,
    ) -> dict[int, WriteResult]:
        """Write one chunk as a transaction, dropping duplicates and retrying lost head races.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            chunk: At most `CHUNK_SIZE` events, in order.
            received_at: When the batch arrived.

        Returns:
            The outcome of every event in the chunk, by request index.
        """
        results: dict[int, WriteResult] = {}
        remaining = list(chunk)
        lost_races = 0
        prepared: dict[tuple[int, str, tuple[str, ...]], _Prepared] = {}
        while remaining:
            head = read_head(self._repo, tenant_id, organization_id)
            key = (head.seq, head.hash, tuple(item.id for item in remaining))
            built = prepared.get(key)
            if built is None:
                built = prepared[key] = self._prepare(tenant_id, organization_id, remaining, head, received_at)
            self._facets.record(tenant_id, organization_id, [item.event for item in remaining])
            outcome = self._attempt(tenant_id, organization_id, remaining, head, built)
            if outcome is None:
                lost_races += 1
                if lost_races >= MAX_HEAD_ATTEMPTS:
                    results.update({item.index: BUSY for item in remaining})
                    return results
                self._sleep(_jitter(lost_races))
                continue
            results.update(outcome)
            remaining = [item for item in remaining if item.index not in outcome]
        return results

    def _prepare(
        self,
        tenant_id: str,
        organization_id: str,
        remaining: Sequence[_Pending],
        head: StreamHead,
        received_at: datetime,
    ) -> _Prepared:
        """Build the transaction that writes the remaining events onto `head`.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            remaining: The events still to write, in order.
            head: The head to chain them onto.
            received_at: When the batch arrived.

        Returns:
            The actions, their roles, the events' hashes and the request token.
        """
        actions, roles, hashes = self._actions(tenant_id, organization_id, remaining, head, received_at)
        return _Prepared(
            actions=actions,
            roles=roles,
            hashes=hashes,
            token=request_token(head, [item.id for item in remaining]),
        )

    def _attempt(
        self,
        tenant_id: str,
        organization_id: str,
        remaining: Sequence[_Pending],
        head: StreamHead,
        prepared: _Prepared,
    ) -> dict[int, WriteResult] | None:
        """Try to write the remaining events onto `head` in one transaction.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            remaining: The events still to write, in order.
            head: The head to chain them onto.
            prepared: The transaction built for exactly these events on exactly this head.

        Returns:
            Every event created, or the duplicates found, by request index; None when another
            writer moved the head first.

        Raises:
            TransactionCanceled: When the transaction failed for a reason other than contention.
            ClientError: When DynamoDB refused the write outright.
            BotoCoreError: When the response was lost and the chunk did not land.
        """
        roles, hashes = prepared.roles, prepared.hashes
        try:
            self._repo.transact_write(prepared.actions, client_request_token=prepared.token)
        except TransactionCanceled as cancelled:
            duplicates = (
                self._duplicates(tenant_id, organization_id, cancelled.reasons, roles)
                if cancelled.conditional_check_failed
                else {}
            )
            if duplicates:
                return duplicates
            if not _contended(cancelled):
                raise
            return None
        except ClientError as error:
            if _error_code(error) not in CONTENDED_ERRORS:
                raise
            return (
                _created(remaining, head, hashes)
                if self._committed(tenant_id, organization_id, head, remaining[0])
                else None
            )
        except BotoCoreError:
            if not self._committed(tenant_id, organization_id, head, remaining[0]):
                raise
        return _created(remaining, head, hashes)

    def _committed(self, tenant_id: str, organization_id: str, head: StreamHead, first: _Pending) -> bool:
        """Tell whether a transaction whose response was lost committed after all.

        The chunk's first event would sit right after the head it was chained onto, under
        the id it keeps across retries, so finding it there means the whole chunk landed.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            head: The head the transaction was built on.
            first: The chunk's first event.

        Returns:
            True when the event after `head` is `first`.
        """
        stored = self._repo.get(
            {"PK": stream_pk(tenant_id, organization_id), "SK": event_sk(head.seq + 1)}, consistent=True
        )
        return stored is not None and stored.get("id") == first.id

    def _duplicates(
        self,
        tenant_id: str,
        organization_id: str,
        reasons: Sequence[Mapping[str, object]],
        roles: Sequence[_Pending | None],
    ) -> dict[int, WriteResult]:
        """Resolve every marker whose condition failed to the event it already stored.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            reasons: DynamoDB's cancellation reasons, one per action.
            roles: For each action, the event whose marker it writes, or None for any other action.

        Returns:
            A `duplicate` result per event whose marker is live, by request index.
        """
        found: dict[int, WriteResult] = {}
        for reason, role in zip(reasons, roles, strict=False):
            if role is None or reason.get("Code") != "ConditionalCheckFailed":
                continue
            key = role.event.event.idempotency_key
            if key is None:
                continue
            marker = self._repo.get(
                {"PK": marker_pk(tenant_id, organization_id, key), "SK": MARKER_SK}, consistent=True
            )
            if marker is not None:
                stored_hash = marker.get("hash")
                found[role.index] = WriteResult(
                    "duplicate",
                    str(marker["id"]),
                    int(marker["seq"]),
                    None if stored_hash is None else str(stored_hash),
                )
        return found

    def _actions(
        self,
        tenant_id: str,
        organization_id: str,
        chunk: Sequence[_Pending],
        head: StreamHead,
        received_at: datetime,
    ) -> tuple[list[dict[str, object]], list[_Pending | None], list[str]]:
        """Build one chunk's transaction, chained onto the head just read.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            chunk: The events to write, in order.
            head: The stream head as read.
            received_at: When the batch arrived.

        Returns:
            The actions; for each one the event whose marker it writes or None; and each
            event's hash, in chunk order.
        """
        pk = stream_pk(tenant_id, organization_id)
        actions: list[dict[str, object]] = []
        roles: list[_Pending | None] = []
        hashes: list[str] = []
        not_stored = Attr("PK").not_exists()
        expiry = int((received_at + IDEMPOTENCY_WINDOW).timestamp())
        prev_hash = head.hash
        records = [
            event_record(tenant_id, item.event, item.id, seq, received_at)
            for seq, item in enumerate(chunk, head.seq + 1)
        ]
        sealed_values = self._keyring.encrypt_many(
            tenant_id,
            [(sealed_plaintext(record), event_bindings(pk, int(str(record["seq"])))) for record in records],
            purpose=EVENT_PURPOSE,
        )
        for seq, (item, record, sealed) in enumerate(zip(chunk, records, sealed_values, strict=True), head.seq + 1):
            event_hash = link(prev_hash, record)
            stored = event_item(record, item.event, prev_hash=prev_hash, event_hash=event_hash, sealed=sealed)
            actions.append(self._repo.put_action(stored, condition=not_stored))
            roles.append(None)
            hashes.append(event_hash)
            prev_hash = event_hash
            key = item.event.event.idempotency_key
            if key is not None:
                marker = {
                    "PK": marker_pk(tenant_id, organization_id, key),
                    "SK": MARKER_SK,
                    "id": item.id,
                    "seq": seq,
                    "hash": event_hash,
                    TTL_ATTRIBUTE: expiry,
                }
                lapsed = Attr(TTL_ATTRIBUTE).lt(int(received_at.timestamp()))
                actions.append(self._repo.put_action(marker, condition=not_stored | lapsed))
                roles.append(item)
        last = StreamHead(seq=head.seq + len(chunk), hash=prev_hash, listed=True)
        actions.append(
            self._repo.put_action(
                head_item(tenant_id, organization_id, last, iso(received_at)), condition=head_condition(head)
            )
        )
        roles.append(None)
        dirty_since = head.dirty_since or iso(received_at)
        actions.append(self._repo.put_action(dirty_item(tenant_id, organization_id, last, dirty_since)))
        roles.append(None)
        if not head.listed:
            actions.append(self._repo.put_action(organization_item(tenant_id, organization_id)))
            roles.append(None)
        return actions, roles, hashes


def _created(chunk: Sequence[_Pending], head: StreamHead, hashes: Sequence[str]) -> dict[int, WriteResult]:
    """Report a committed chunk's events as created, in order after `head`.

    Args:
        chunk: The events the transaction wrote.
        head: The head it was chained onto.
        hashes: Each event's hash, in chunk order.

    Returns:
        A `created` result per event, by request index.
    """
    return {
        item.index: WriteResult("created", item.id, head.seq + offset, hashes[offset - 1])
        for offset, item in enumerate(chunk, 1)
    }


def read_head(repository: Repository, tenant_id: str, organization_id: str) -> StreamHead:
    """Read a stream's head and its dirty mark, consistently.

    Args:
        repository: The repository over the event table.
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        The head, or `NEW_STREAM` when the stream has no events.
    """
    item = repository.get({"PK": stream_pk(tenant_id, organization_id), "SK": HEAD_SK}, consistent=True)
    if item is None:
        return NEW_STREAM
    mark = repository.get({"PK": dirty_pk(tenant_id, organization_id), "SK": DIRTY_SK}, consistent=True)
    dirty_since = None if mark is None else mark.get(DIRTY_SINCE)
    return StreamHead(
        seq=int(item["seq"]),
        hash=str(item["hash"]),
        dirty_since=None if dirty_since is None else str(dirty_since),
        listed=item.get(LISTED) is True,
    )


def event_bindings(pk: str, seq: int) -> dict[str, str]:
    """Build the additional data an event's sealed fields are bound to.

    Args:
        pk: The stream partition key.
        seq: The event's sequence.

    Returns:
        The stream and sequence, so a sealed value moved to another event will not open.
    """
    return {"stream": pk, "seq": str(seq)}


def event_record(
    tenant_id: str, validated: ValidatedEvent, event_id: str, seq: int, received_at: datetime
) -> dict[str, JsonValue]:
    """Build an event's plaintext record: every hashed field it carries, sensitive ones included.

    Args:
        tenant_id: The tenant.
        validated: The validated event.
        event_id: The server-minted ULID.
        seq: The event's sequence in its stream.
        received_at: When the batch arrived.

    Returns:
        The record, with no None values.
    """
    event = validated.event
    optional: dict[str, JsonValue] = {
        "idempotency_key": event.idempotency_key,
        "target": None if event.target is None else event.target.model_dump(mode="json", exclude_none=True),
        "payload": event.payload,
        "before": event.before,
        "after": event.after,
        "reason": event.reason,
    }
    record: dict[str, JsonValue] = {
        "schema_version": SCHEMA_VERSION,
        "tenant_id": tenant_id,
        "organization_id": event.organization_id,
        "seq": seq,
        "id": event_id,
        "occurred_at": iso(event.occurred_at),
        "received_at": iso(received_at),
        "action": event.action,
        "actor": event.actor.model_dump(mode="json", exclude_none=True),
        "context": validated.context,
        "outcome": event.outcome,
        "dry_run": event.dry_run,
    }
    record.update({name: value for name, value in optional.items() if value is not None})
    return record


def sealed_plaintext(record: Mapping[str, JsonValue]) -> bytes:
    """Serialise the sensitive fields of a record, the bytes that get sealed.

    Args:
        record: The event's plaintext record.

    Returns:
        Canonical JSON of the present sensitive fields, each of `SEALED_PATHS` under its own name.
    """
    secret: dict[str, JsonValue] = {name: record[name] for name in SEALED_FIELDS if name in record}
    for path, name in SEALED_PATHS:
        value = _at(record, path)
        if value is not None:
            secret[name] = value
    return rfc8785.dumps(secret)


def _at(value: JsonValue | Mapping[str, JsonValue], path: Sequence[str]) -> JsonValue:
    """Read a nested field.

    Args:
        value: The object to read from.
        path: The keys leading to the field.

    Returns:
        The field, or None when any step is absent.
    """
    found: object = value
    for key in path:
        if not isinstance(found, dict):
            return None
        found = found.get(key)
    return _plain(found)


def _without(value: JsonValue, path: Sequence[str]) -> JsonValue:
    """Copy an object without one nested field.

    Args:
        value: The object.
        path: The keys leading to the field to drop.

    Returns:
        The copy, or `value` itself when the path does not lead anywhere.
    """
    if not path or not isinstance(value, dict) or path[0] not in value:
        return value
    head, *rest = path
    if not rest:
        return {key: inner for key, inner in value.items() if key != head}
    return {**value, head: _without(value[head], rest)}


def _with(value: JsonValue, path: Sequence[str], field: JsonValue) -> JsonValue:
    """Copy an object with one nested field set, inside objects that already exist.

    Args:
        value: The object.
        path: The keys leading to the field.
        field: The value to put there.

    Returns:
        The copy, or `value` itself when an enclosing object is missing.
    """
    if not path or not isinstance(value, dict):
        return value
    head, *rest = path
    if not rest:
        return {**value, head: field}
    if head not in value:
        return value
    return {**value, head: _with(value[head], rest, field)}


def organization_partition(tenant_id: str, organization_id: str) -> str:
    """Build the `by_organization` partition key of one organization.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        `O#<tenant>#<org>`.
    """
    return f"O#{tenant_id}#{organization_id}"


def actor_partition(tenant_id: str, organization_id: str, actor_id: str) -> str:
    """Build the `by_actor` partition key of one actor in one organization.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        actor_id: The actor's id.

    Returns:
        `A#<tenant>#<org>#<actor_id>`.
    """
    return f"A#{tenant_id}#{organization_id}#{actor_id}"


def action_partition(tenant_id: str, organization_id: str, action: str) -> str:
    """Build the `by_action` partition key of one action in one organization.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        action: The action name.

    Returns:
        `X#<tenant>#<org>#<action>`.
    """
    return f"X#{tenant_id}#{organization_id}#{action}"


def target_partition(tenant_id: str, organization_id: str, target_type: str, target_id: str) -> str:
    """Build the `by_target` partition key of one target in one organization.

    A target type never holds `#`, so the type and id cannot run into each other.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        target_type: The target's type.
        target_id: The target's id.

    Returns:
        `G#<tenant>#<org>#<target_type>#<target_id>`.
    """
    return f"G#{tenant_id}#{organization_id}#{target_type}#{target_id}"


def event_time(occurred_at: str, event_id: str) -> str:
    """Build the query indexes' sort key, which orders events by when they happened.

    Args:
        occurred_at: The event's stored `occurred_at`.
        event_id: The event's id, which breaks ties.

    Returns:
        `<occurred_at>#<id>`.
    """
    return f"{occurred_at}#{event_id}"


def query_keys(
    tenant_id: str,
    organization_id: str,
    *,
    actor_id: str,
    action: str,
    target: tuple[str, str] | None,
) -> dict[str, str]:
    """Build an event's query index keys.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        actor_id: The actor's id.
        action: The action name.
        target: The target's type and id, or None when the event has no target.

    Returns:
        The partition key of every query index the event belongs to.
    """
    keys = {
        ORGANIZATION_PK: organization_partition(tenant_id, organization_id),
        ACTOR_PK: actor_partition(tenant_id, organization_id, actor_id),
        ACTION_PK: action_partition(tenant_id, organization_id, action),
    }
    if target is not None:
        keys[TARGET_PK] = target_partition(tenant_id, organization_id, *target)
    return keys


def event_item(
    record: Mapping[str, JsonValue],
    validated: ValidatedEvent,
    *,
    prev_hash: str,
    event_hash: str,
    sealed: str,
) -> Item:
    """Build the stored item for one event: its record minus the sealed fields, plus its links.

    The flat summary attributes are what query indexes project, and the correlation keys
    exist only when the event carries a correlation id, which keeps `by_correlation`
    sparse. `environment` and the correlation id are read off the plaintext context into
    those keys, as an index cannot see inside `sealed`.

    Args:
        record: The event's plaintext record.
        validated: The validated event, for the summary attributes.
        prev_hash: The previous event's hash.
        event_hash: This event's hash.
        sealed: The envelope over `sealed_plaintext(record)`.

    Returns:
        The item, with no None values.
    """
    event = validated.event
    plain: JsonValue = {name: value for name, value in record.items() if name not in SEALED_FIELDS}
    for path, _ in SEALED_PATHS:
        plain = _without(plain, path)
    item: Item = dict(plain) if isinstance(plain, dict) else {}
    tenant_id = str(record["tenant_id"])
    seq = int(str(record["seq"]))
    item.update(
        {
            "PK": stream_pk(tenant_id, event.organization_id),
            "SK": event_sk(seq),
            "prev_hash": prev_hash,
            "hash": event_hash,
            "sealed": sealed,
            "actor_id": event.actor.id,
        }
    )
    item.update(
        query_keys(
            tenant_id,
            event.organization_id,
            actor_id=event.actor.id,
            action=event.action,
            target=None if event.target is None else (event.target.type, event.target.id),
        )
    )
    item[EVENT_TIME] = event_time(str(record["occurred_at"]), str(record["id"]))
    summary: dict[str, object | None] = {
        "target_type": None if event.target is None else event.target.type,
        "target_id": None if event.target is None else event.target.id,
        "environment": _unredacted(validated, "environment"),
    }
    item.update({name: value for name, value in summary.items() if value is not None})
    correlation_id = _unredacted(validated, "correlation_id")
    if correlation_id is not None:
        item[CORRELATION_PK] = f"C#{tenant_id}#{event.organization_id}#{correlation_id}"
        item[CORRELATION_SK] = f"{record['occurred_at']}#{record['id']}"
    return item


def _unredacted(validated: ValidatedEvent, field: str) -> str | None:
    """Read a typed context field for a flat attribute or index key, only if redaction left it alone.

    Flat attributes and index keys cannot be scrubbed later, so a value redaction changed in
    any way is left out of them; the redacted form stays in the stored `context`.

    Args:
        validated: The validated event, whose `context` is already redacted.
        field: The typed context field, such as `environment` or `correlation_id`.

    Returns:
        The value, or None when it is absent or was redacted.
    """
    submitted = None if validated.event.context is None else getattr(validated.event.context, field)
    stored = validated.context.get(field)
    if submitted is None or stored != submitted or not isinstance(stored, str):
        return None
    return stored


def open_record(item: Mapping[str, object], plaintext: bytes) -> dict[str, JsonValue]:
    """Rebuild an event's plaintext record from its stored item and opened `sealed` bytes.

    The inverse of `event_item` and `sealed_plaintext`: what `chain.verify` checks. The
    item's index attributes are recomputed from the rebuilt record and must match, since the
    hash does not cover them and a query trusts them.

    Args:
        item: The stored event item, as DynamoDB returns it.
        plaintext: The opened `sealed` attribute.

    Returns:
        The record, with `prev_hash` and `hash` alongside its hashed fields.

    Raises:
        TypeError: When the sealed fields are not a JSON object.
        DerivedAttributeMismatchError: When an index attribute disagrees with the record.
    """
    secret = _plain(json.loads(plaintext))
    if not isinstance(secret, dict):
        msg = "sealed event fields are not an object"
        raise TypeError(msg)
    record: dict[str, JsonValue] = {
        name: _plain(item[name]) for name in (*HASHED_FIELDS, "prev_hash", "hash") if name in item
    }
    record.update({name: secret[name] for name in SEALED_FIELDS if name in secret})
    rebuilt: JsonValue = record
    for path, name in SEALED_PATHS:
        if name in secret:
            rebuilt = _with(rebuilt, path, secret[name])
    opened = dict(rebuilt) if isinstance(rebuilt, dict) else record
    check_derived_attributes(item, opened)
    return opened


def derived_attributes(record: Mapping[str, JsonValue]) -> dict[str, object | None]:
    """Recompute the index attributes an event item carries from its plaintext record.

    `environment` and the correlation keys are left out of an item when redaction changed
    them, so they map here to the value they must hold when present.

    Args:
        record: The event's plaintext record.

    Returns:
        Each derived attribute's expected value, None where it must be absent.
    """
    tenant_id = str(record.get("tenant_id"))
    organization_id = str(record.get("organization_id"))
    seq = record.get("seq")
    actor = record.get("actor")
    target = record.get("target")
    context = record.get("context")
    actor_id = actor.get("id") if isinstance(actor, dict) else None
    target_type = target.get("type") if isinstance(target, dict) else None
    target_id = target.get("id") if isinstance(target, dict) else None
    environment = context.get("environment") if isinstance(context, dict) else None
    correlation_id = context.get("correlation_id") if isinstance(context, dict) else None
    action = record.get("action")
    keys = query_keys(
        tenant_id,
        organization_id,
        actor_id=str(actor_id),
        action=str(action),
        target=None if target_type is None or target_id is None else (str(target_type), str(target_id)),
    )
    return {
        "PK": stream_pk(tenant_id, organization_id),
        "SK": event_sk(seq) if isinstance(seq, int) else None,
        ORGANIZATION_PK: keys[ORGANIZATION_PK],
        ACTOR_PK: keys[ACTOR_PK],
        ACTION_PK: keys[ACTION_PK],
        TARGET_PK: keys.get(TARGET_PK),
        EVENT_TIME: event_time(str(record.get("occurred_at")), str(record.get("id"))),
        "actor_id": actor_id,
        "target_type": target_type,
        "target_id": target_id,
        "environment": environment,
        CORRELATION_PK: None if correlation_id is None else f"C#{tenant_id}#{organization_id}#{correlation_id}",
        CORRELATION_SK: None if correlation_id is None else f"{record.get('occurred_at')}#{record.get('id')}",
    }


OPTIONAL_DERIVED: Final = frozenset({"environment", CORRELATION_PK, CORRELATION_SK})
"""Derived attributes an item may omit though its record has a value, because redaction changed it."""


def check_derived_attributes(item: Mapping[str, object], record: Mapping[str, JsonValue]) -> None:
    """Check that an event item's index attributes are exactly what its record derives.

    Args:
        item: The stored event item.
        record: The plaintext record rebuilt from it.

    Raises:
        DerivedAttributeMismatchError: At the first attribute that disagrees.
    """
    for name, expected in derived_attributes(record).items():
        stored = item.get(name)
        if stored is None and (expected is None or name in OPTIONAL_DERIVED):
            continue
        if stored != expected:
            msg = f"{name} does not match the hashed record"
            raise DerivedAttributeMismatchError(msg)


def _plain(value: object) -> JsonValue:
    """Convert a value read back from DynamoDB or JSON into plain JSON types.

    DynamoDB returns every number as a `Decimal`; an integral one becomes an `int` and any
    other a `float`, which is how it was submitted.

    Args:
        value: The value to convert.

    Returns:
        The value as JSON types.

    Raises:
        TypeError: When the value holds something JSON cannot.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {str(name): _plain(inner) for name, inner in value.items()}
    if isinstance(value, list):
        return [_plain(inner) for inner in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    msg = f"{type(value).__name__} is not JSON"
    raise TypeError(msg)
