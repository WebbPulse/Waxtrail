"""Exactly-once event storage on the single table, one stream at a time.

A stream is one `(tenant, organization)` pair. Its events are appended in request order
under a per-stream sequence held on the stream head item, in chunks of `CHUNK_SIZE`, each
chunk one `TransactWriteItems`: a conditional put per event, a conditional put per
idempotency marker, and a conditional update of the head. A marker that already exists turns
its event into a duplicate of the stored one; a head that moved under us is a concurrent
writer, retried with jittered backoff and then reported as `stream_busy`.

| Item | PK | SK |
|---|---|---|
| Event | `S#<tenant>#<org>` | `E#<seq, 20 digits>` |
| Stream head | `S#<tenant>#<org>` | `HEAD` |
| Idempotency marker | `I#<tenant>#<org>#<key>` | `I` |
"""

from __future__ import annotations

import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import TransactionCanceled, new_ulid

from waxtrail.db import CORRELATION_PK, CORRELATION_SK, TTL_ATTRIBUTE
from waxtrail.domains.events.schema import SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from webbpulse.dynamodb import Item, Repository

    from waxtrail.domains.events.schema import ValidatedEvent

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

WriteStatus = Literal["created", "duplicate", "stream_busy"]


@dataclass(frozen=True, slots=True)
class WriteResult:
    """What happened to one event.

    Attributes:
        status: `created`, `duplicate` of an already stored event, or `stream_busy`.
        id: The stored event's id, None when busy.
        seq: The stored event's stream sequence, None when busy.
    """

    status: WriteStatus
    id: str | None = None
    seq: int | None = None


BUSY: Final = WriteResult(status="stream_busy")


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

    def __init__(self, repository: Repository, *, sleep: Callable[[float], None] = time.sleep) -> None:
        """Bind the store to the event table.

        Args:
            repository: The repository over the single event table.
            sleep: How to pause between head retries, replaceable in tests.
        """
        self._repo = repository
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
                stored if stored.status == "stream_busy" else WriteResult("duplicate", stored.id, stored.seq)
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
            head = self._head_seq(tenant_id, organization_id)
            actions, roles = self._actions(tenant_id, organization_id, remaining, head, received_at)
            try:
                self._repo.transact_write(actions)
            except TransactionCanceled as cancelled:
                duplicates = (
                    self._duplicates(tenant_id, organization_id, cancelled.reasons, roles)
                    if cancelled.conditional_check_failed
                    else {}
                )
                if duplicates:
                    results.update(duplicates)
                    remaining = [item for item in remaining if item.index not in duplicates]
                    continue
                if not _contended(cancelled):
                    raise
            except ClientError as error:
                if _error_code(error) not in CONTENDED_ERRORS:
                    raise
            else:
                results.update(
                    {
                        item.index: WriteResult("created", item.id, head + offset)
                        for offset, item in enumerate(remaining, 1)
                    }
                )
                return results
            lost_races += 1
            if lost_races >= MAX_HEAD_ATTEMPTS:
                results.update({item.index: BUSY for item in remaining})
                return results
            self._sleep(_jitter(lost_races))
        return results

    def _head_seq(self, tenant_id: str, organization_id: str) -> int:
        """Read a stream's last sequence, consistently.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.

        Returns:
            The last stored sequence, zero for a new stream.
        """
        item = self._repo.get({"PK": stream_pk(tenant_id, organization_id), "SK": HEAD_SK}, consistent=True)
        return 0 if item is None else int(item["seq"])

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
                found[role.index] = WriteResult("duplicate", str(marker["id"]), int(marker["seq"]))
        return found

    def _actions(
        self,
        tenant_id: str,
        organization_id: str,
        chunk: Sequence[_Pending],
        head: int,
        received_at: datetime,
    ) -> tuple[list[dict[str, object]], list[_Pending | None]]:
        """Build one chunk's transaction against the head sequence just read.

        Args:
            tenant_id: The tenant.
            organization_id: The organization.
            chunk: The events to write, in order.
            head: The stream's last sequence.
            received_at: When the batch arrived.

        Returns:
            The actions, and for each one the event whose marker it writes or None.
        """
        pk = stream_pk(tenant_id, organization_id)
        actions: list[dict[str, object]] = []
        roles: list[_Pending | None] = []
        not_stored = Attr("PK").not_exists()
        expiry = int((received_at + IDEMPOTENCY_WINDOW).timestamp())
        for seq, item in enumerate(chunk, head + 1):
            actions.append(
                self._repo.put_action(
                    event_item(tenant_id, item.event, item.id, seq, received_at), condition=not_stored
                )
            )
            roles.append(None)
            key = item.event.event.idempotency_key
            if key is not None:
                marker = {
                    "PK": marker_pk(tenant_id, organization_id, key),
                    "SK": MARKER_SK,
                    "id": item.id,
                    "seq": seq,
                    TTL_ATTRIBUTE: expiry,
                }
                lapsed = Attr(TTL_ATTRIBUTE).lt(int(received_at.timestamp()))
                actions.append(self._repo.put_action(marker, condition=not_stored | lapsed))
                roles.append(item)
        actions.append(
            self._repo.update_action(
                {"PK": pk, "SK": HEAD_SK},
                update_expression="SET #seq = :seq, updated_at = :now",
                expression_names={"#seq": "seq"},
                expression_values={":seq": head + len(chunk), ":now": iso(received_at)}
                | ({":expected": head} if head else {}),
                condition="#seq = :expected" if head else "attribute_not_exists(PK)",
            )
        )
        roles.append(None)
        return actions, roles


def event_item(tenant_id: str, validated: ValidatedEvent, event_id: str, seq: int, received_at: datetime) -> Item:
    """Build the stored item for one event.

    Nested objects are kept as submitted (after redaction); the flat summary attributes
    are what query indexes project, and the correlation keys exist only when the event
    carries a correlation id, which keeps `by_correlation` sparse.

    Args:
        tenant_id: The tenant.
        validated: The validated event.
        event_id: The server-minted ULID.
        seq: The event's sequence in its stream.
        received_at: When the batch arrived.

    Returns:
        The item, with no None values.
    """
    event = validated.event
    occurred_at = iso(event.occurred_at)
    optional: dict[str, object | None] = {
        "idempotency_key": event.idempotency_key,
        "target": None if event.target is None else event.target.model_dump(mode="json", exclude_none=True),
        "payload": event.payload,
        "before": event.before,
        "after": event.after,
        "reason": event.reason,
        "target_type": None if event.target is None else event.target.type,
        "target_id": None if event.target is None else event.target.id,
        "target_label": None if event.target is None else event.target.label,
        "environment": _unredacted(validated, "environment"),
    }
    item: Item = {
        "PK": stream_pk(tenant_id, event.organization_id),
        "SK": event_sk(seq),
        "id": event_id,
        "seq": seq,
        "schema_version": SCHEMA_VERSION,
        "tenant_id": tenant_id,
        "organization_id": event.organization_id,
        "action": event.action,
        "occurred_at": occurred_at,
        "received_at": iso(received_at),
        "actor": event.actor.model_dump(mode="json", exclude_none=True),
        "actor_id": event.actor.id,
        "context": validated.context,
        "outcome": event.outcome,
        "dry_run": event.dry_run,
    }
    item.update({name: value for name, value in optional.items() if value is not None})
    correlation_id = _unredacted(validated, "correlation_id")
    if correlation_id is not None:
        item[CORRELATION_PK] = f"C#{tenant_id}#{event.organization_id}#{correlation_id}"
        item[CORRELATION_SK] = f"{occurred_at}#{event_id}"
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
