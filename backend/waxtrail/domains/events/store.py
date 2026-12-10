"""Exactly-once event storage on the single table, one stream at a time.

A stream is one `(tenant, organization)` pair. Its events are appended in request order
under a per-stream sequence held on the stream head item, in chunks of `CHUNK_SIZE`, each
chunk one `TransactWriteItems`: a conditional put per event, a conditional put per
idempotency marker, and a conditional put of the head. A marker that already exists turns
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

A head that moves is marked dirty in the sparse `dirty` index until the checkpoint job
anchors it.

| Item | PK | SK |
|---|---|---|
| Event | `S#<tenant>#<org>` | `E#<seq, 20 digits>` |
| Stream head | `S#<tenant>#<org>` | `HEAD` |
| Idempotency marker | `I#<tenant>#<org>#<key>` | `I` |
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
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import TransactionCanceled, new_ulid

from waxtrail.db import CORRELATION_PK, CORRELATION_SK, DIRTY_SHARD, DIRTY_SHARDS, DIRTY_SINCE, TTL_ATTRIBUTE
from waxtrail.domains.events.chain import GENESIS_HASH, HASHED_FIELDS, link
from waxtrail.domains.events.schema import SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pydantic import JsonValue
    from webbpulse.dynamodb import Item, Repository

    from waxtrail.domains.events.schema import ValidatedEvent
    from waxtrail.keyring import TenantKeyring

CHUNK_SIZE: Final = 45
"""Events per transaction: two actions each plus the head stays under DynamoDB's 100."""

MAX_HEAD_ATTEMPTS: Final = 5
"""How many times a chunk is tried against a moving stream head before it is `stream_busy`."""

BACKOFF_BASE_SECONDS: Final = 0.02
"""The first backoff ceiling after a lost head race; each attempt doubles it."""

IDEMPOTENCY_WINDOW: Final = timedelta(days=7)
"""How long an idempotency key suppresses a replay."""

HEAD_SK: Final = "HEAD"
MARKER_SK: Final = "I"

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
    """

    seq: int
    hash: str
    dirty_since: str | None = None


NEW_STREAM: Final = StreamHead(seq=0, hash=GENESIS_HASH)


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
    """Build a stream head item, dirty when `head.dirty_since` is set.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.
        head: The head's sequence, hash and dirty mark.
        updated_at: When the head last moved.

    Returns:
        The item.
    """
    pk = stream_pk(tenant_id, organization_id)
    item: Item = {
        "PK": pk,
        "SK": HEAD_SK,
        "seq": head.seq,
        "hash": head.hash,
        "tenant_id": tenant_id,
        "organization_id": organization_id,
        "updated_at": updated_at,
    }
    if head.dirty_since is not None:
        item[DIRTY_SHARD] = dirty_shard(pk)
        item[DIRTY_SINCE] = head.dirty_since
    return item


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
        keyring: TenantKeyring,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Bind the store to the event table and the tenant keyring.

        Args:
            repository: The repository over the single event table.
            keyring: Seals each event's sensitive fields under its tenant's KEK.
            sleep: How to pause between head retries, replaceable in tests.
        """
        self._repo = repository
        self._keyring = keyring
        self._sleep = sleep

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
        while remaining:
            head = read_head(self._repo, tenant_id, organization_id)
            outcome = self._attempt(tenant_id, organization_id, remaining, head, received_at)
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

    def _attempt(
        self,
        tenant_id: str,
        organization_id: str,
        remaining: Sequence[_Pending],
        head: StreamHead,
        received_at: datetime,
    ) -> dict[int, WriteResult] | None:
        """Try to write the remaining events onto `head` in one transaction.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            remaining: The events still to write, in order.
            head: The head to chain them onto.
            received_at: When the batch arrived.

        Returns:
            Every event created, or the duplicates found, by request index; None when another
            writer moved the head first.

        Raises:
            TransactionCanceled: When the transaction failed for a reason other than contention.
            ClientError: When DynamoDB refused the write outright.
            BotoCoreError: When the response was lost and the chunk did not land.
        """
        actions, roles, hashes = self._actions(tenant_id, organization_id, remaining, head, received_at)
        try:
            self._repo.transact_write(actions)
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
        for seq, item in enumerate(chunk, head.seq + 1):
            record = event_record(tenant_id, item.event, item.id, seq, received_at)
            event_hash = link(prev_hash, record)
            sealed = self._keyring.encrypt(
                tenant_id, sealed_plaintext(record), purpose=EVENT_PURPOSE, bindings=event_bindings(pk, seq)
            )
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
        last = StreamHead(seq=head.seq + len(chunk), hash=prev_hash, dirty_since=head.dirty_since or iso(received_at))
        actions.append(
            self._repo.put_action(
                head_item(tenant_id, organization_id, last, iso(received_at)), condition=head_condition(head)
            )
        )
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
    """Read a stream's head, consistently.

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
    dirty_since = item.get(DIRTY_SINCE)
    return StreamHead(
        seq=int(item["seq"]),
        hash=str(item["hash"]),
        dirty_since=None if dirty_since is None else str(dirty_since),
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

    The inverse of `event_item` and `sealed_plaintext`: what `chain.verify` checks.

    Args:
        item: The stored event item, as DynamoDB returns it.
        plaintext: The opened `sealed` attribute.

    Returns:
        The record, with `prev_hash` and `hash` alongside its hashed fields.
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
    return dict(rebuilt) if isinstance(rebuilt, dict) else record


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
