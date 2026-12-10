"""Stored events form one linear, verifiable hash chain per stream, with sensitive fields sealed."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from boto3.dynamodb.conditions import Key
from webbpulse.dynamodb import Repository

from waxtrail.db import DIRTY_SHARD, TABLE, repository
from waxtrail.domains.events.chain import GENESIS_HASH, verify
from waxtrail.domains.events.schema import ValidatedEvent, validate_event
from waxtrail.domains.events.store import (
    EVENT_PURPOSE,
    EventStore,
    event_bindings,
    open_record,
    read_head,
    stream_pk,
)
from waxtrail.keyring import get_keyring
from waxtrail.settings import get_settings

from .test_events_ingest import bearer, make_event, post

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from pydantic import JsonValue


@pytest.fixture
def headers(table: Table) -> dict[str, str]:
    """Mint a key for tenant `t_a`.

    Args:
        table: The mocked tables, created first.

    Returns:
        The Authorization header.
    """
    _ = table
    return bearer("t_a")


def stored_events(table: Table, tenant_id: str, organization_id: str = "ws_1") -> list[dict[str, Any]]:
    """Read a stream's event items in sequence order.

    Args:
        table: The event table.
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        The items.
    """
    response = table.query(
        KeyConditionExpression=Key("PK").eq(stream_pk(tenant_id, organization_id)) & Key("SK").begins_with("E#"),
        ConsistentRead=True,
    )
    return list(response["Items"])


def plaintext(item: Mapping[str, Any]) -> dict[str, JsonValue]:
    """Open a stored event's sealed fields and rebuild its plaintext record.

    Args:
        item: The stored item.

    Returns:
        The record, with its links.
    """
    opened = get_keyring().decrypt(
        str(item["tenant_id"]),
        str(item["sealed"]),
        purpose=EVENT_PURPOSE,
        bindings=event_bindings(str(item["PK"]), int(item["seq"])),
    )
    return open_record(item, opened)


def validated(**overrides: object) -> ValidatedEvent:
    """Validate a made-up event.

    Args:
        **overrides: Fields to set on the event.

    Returns:
        The validated event.
    """
    outcome = validate_event(make_event(**overrides), received_at=datetime.now(UTC))
    assert isinstance(outcome, ValidatedEvent)
    return outcome


def test_ingested_events_chain_from_genesis_and_the_head_holds_the_last_hash(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """Each result carries its hash, the stored stream verifies, and the head is dirty."""
    first = post(client, headers, [make_event(), make_event(payload={"n": 1.5})]).json()["results"]
    second = post(client, headers, [make_event(before={"a": 1}, after={"a": 2}, reason="fix")]).json()["results"]

    items = stored_events(table, "t_a")
    records = [plaintext(item) for item in items]
    assert items[0]["prev_hash"] == GENESIS_HASH
    assert verify(records) == second[0]["hash"]
    assert [record["hash"] for record in records] == [result["hash"] for result in (*first, *second)]
    head = read_head(Repository(TABLE, prefix=get_settings().dynamodb_table_prefix), "t_a", "ws_1")
    assert (head.seq, head.hash) == (3, second[0]["hash"])
    assert head.dirty_since is not None


def test_sensitive_fields_are_sealed_and_hashed_in_plaintext(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """IP, context, payload, before, after and reason are only inside `sealed`."""
    event = make_event(
        actor={"id": "usr_1", "ip": "203.0.113.7"},
        context={"environment": "prod", "region": "eu"},
        payload={"secret_plan": "tuesday"},
        before={"tier": "free"},
        after={"tier": "pro"},
        reason="upgrade requested",
    )
    post(client, headers, [event])

    (item,) = stored_events(table, "t_a")
    for name in ("context", "payload", "before", "after", "reason"):
        assert name not in item
    assert "ip" not in item["actor"]
    assert "tuesday" not in str(item)
    assert "203.0.113.7" not in str(item)
    record = plaintext(item)
    assert record["payload"] == {"secret_plan": "tuesday"}
    assert record["actor"] == {"id": "usr_1", "kind": "user", "ip": "203.0.113.7", "amr": []}
    assert record["reason"] == "upgrade requested"
    assert verify([record]) == item["hash"]


def test_a_sealed_value_moved_to_another_event_does_not_open(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """The sealed fields are bound to their stream and sequence."""
    post(client, headers, [make_event(payload={"a": 1}), make_event(payload={"a": 2})])
    first, second = stored_events(table, "t_a")

    with pytest.raises(Exception, match="authenticate"):
        plaintext({**second, "sealed": first["sealed"]})


def test_a_replayed_idempotency_key_returns_the_stored_hash(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """A duplicate reports the original event's hash, and adds nothing to the chain."""
    created = post(client, headers, [make_event(idempotency_key="k1")]).json()["results"][0]
    duplicate = post(client, headers, [make_event(idempotency_key="k1")]).json()["results"][0]

    assert duplicate["status"] == "duplicate"
    assert duplicate["hash"] == created["hash"]
    assert len(stored_events(table, "t_a")) == 1


class AtomicRepository(Repository):
    """A repository whose transactions are serialised, as DynamoDB's are atomic and moto's are not."""

    lock = threading.Lock()

    def transact_write(self, actions: Sequence[Mapping[str, Any]], *, client_request_token: str | None = None) -> None:
        """Run the transaction while holding the shared lock.

        Args:
            actions: The transaction's actions.
            client_request_token: The idempotency token.
        """
        with self.lock:
            super().transact_write(actions, client_request_token=client_request_token)


@pytest.mark.usefixtures("table")
def test_concurrent_writers_to_one_stream_build_one_linear_chain() -> None:
    """However the writers interleave, sequences are contiguous and every event links to the one before."""
    keyring = get_keyring()
    prefix = get_settings().dynamodb_table_prefix
    writers, batches_each, batch_size = 6, 3, 4

    def write(writer: int) -> list[int]:
        store = EventStore(AtomicRepository(TABLE, prefix=prefix), keyring)
        created: list[int] = []
        for batch in range(batches_each):
            events = [(index, validated(payload={"w": writer, "b": batch, "i": index})) for index in range(batch_size)]
            results = store.append_batch("t_a", events, received_at=datetime.now(UTC))
            created.extend(result.seq for result in results.values() if result.seq is not None)
        return created

    with ThreadPoolExecutor(max_workers=writers) as pool:
        seqs = [seq for created in pool.map(write, range(writers)) for seq in created]

    repo = Repository(TABLE, prefix=prefix)
    items = list(repo.iter_query(Key("PK").eq(stream_pk("t_a", "ws_1")) & Key("SK").begins_with("E#"), consistent=True))
    assert sorted(seqs) == list(range(1, len(items) + 1))
    assert len(items) > 0
    head = read_head(repo, "t_a", "ws_1")
    assert verify([plaintext(item) for item in items]) == head.hash
    assert head.seq == len(items)


class InterleavingRepository(Repository):
    """A repository where a competing writer commits one event just before our first transaction."""

    def __init__(self, competitor: EventStore) -> None:
        """Bind to the event table with a competitor to run once.

        Args:
            competitor: The other writer's store.
        """
        super().__init__(TABLE, prefix=get_settings().dynamodb_table_prefix)
        self.competitor: EventStore | None = competitor

    def transact_write(self, actions: Sequence[Mapping[str, Any]], *, client_request_token: str | None = None) -> None:
        """Let the competitor win the head once, then run the transaction.

        Args:
            actions: The transaction's actions.
            client_request_token: The idempotency token.
        """
        competitor, self.competitor = self.competitor, None
        if competitor is not None:
            competitor.append_batch("t_a", [(0, validated(action="issue.deleted"))], received_at=datetime.now(UTC))
        super().transact_write(actions, client_request_token=client_request_token)


@pytest.mark.usefixtures("table")
def test_a_writer_that_loses_the_head_rechains_onto_the_winner() -> None:
    """The losing chunk is rebuilt on the winner's hash, not on the head it first read."""
    keyring = get_keyring()
    prefix = get_settings().dynamodb_table_prefix
    competitor = EventStore(Repository(TABLE, prefix=prefix), keyring)
    store = EventStore(InterleavingRepository(competitor), keyring, sleep=lambda _: None)

    results = store.append_batch("t_a", [(0, validated()), (1, validated())], received_at=datetime.now(UTC))

    assert [results[0].seq, results[1].seq] == [2, 3]
    items = list(
        Repository(TABLE, prefix=prefix).iter_query(
            Key("PK").eq(stream_pk("t_a", "ws_1")) & Key("SK").begins_with("E#"), consistent=True
        )
    )
    records = [plaintext(item) for item in items]
    assert records[0]["action"] == "issue.deleted"
    assert records[1]["prev_hash"] == records[0]["hash"]
    assert verify(records) == results[1].hash


def test_the_head_is_marked_dirty_in_one_stable_shard(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """A moved head joins the sparse `dirty` index; its shard does not change as it moves."""
    _ = table
    repo = Repository(TABLE, prefix=get_settings().dynamodb_table_prefix)
    key = {"PK": stream_pk("t_a", "ws_1"), "SK": "HEAD"}
    post(client, headers, [make_event()])
    first = repo.get(key, consistent=True)
    post(client, headers, [make_event()])
    second = repo.get(key, consistent=True)
    assert first is not None
    assert second is not None

    assert first[DIRTY_SHARD] == second[DIRTY_SHARD]
    assert first["dirty_since"] == second["dirty_since"]


@pytest.mark.parametrize(
    "number", [0.1, -2.5, 1.0, 1e-130, 123456789.125, float(2**53 - 1), -float(2**53 - 1), 2**53 - 1]
)
def test_numbers_that_are_accepted_verify_after_a_round_trip(
    client: TestClient, table: Table, headers: dict[str, str], number: float
) -> None:
    """Whatever ingest accepts canonicalizes the same once read back from DynamoDB and the sealed JSON."""
    result = post(client, headers, [make_event(payload={"n": number}, after={"list": [number]})]).json()["results"][0]

    assert result["status"] == "created"
    (item,) = stored_events(table, "t_a")
    assert verify([plaintext(item)]) == result["hash"]


@pytest.mark.parametrize("number", [float(2**53), -float(2**53), 1e16, 1e125, 2.0**60])
def test_floats_too_large_to_round_trip_are_refused(
    client: TestClient, table: Table, headers: dict[str, str], number: float
) -> None:
    """A float of magnitude 2**53 or more would read back as an unsafe integer, so it is never stored."""
    result = post(client, headers, [make_event(payload={"n": number})]).json()["results"][0]

    assert result["status"] == "invalid"
    assert result["errors"][0]["code"] == "invalid_number"
    assert stored_events(table, "t_a") == []


def test_an_existing_event_item_is_never_overwritten(table: Table) -> None:
    """Every event put is conditional, so a head that lags its events cannot clobber one."""
    settings = get_settings()
    store = EventStore(repository(settings), get_keyring(), sleep=lambda _: None)
    store.append_batch("t_a", [(0, validated())], received_at=datetime.now(UTC))
    (original,) = stored_events(table, "t_a")
    table.delete_item(Key={"PK": original["PK"], "SK": "HEAD"})

    results = store.append_batch("t_a", [(0, validated())], received_at=datetime.now(UTC))

    assert [result.status for result in results.values()] == ["stream_busy"]
    assert stored_events(table, "t_a") == [original]


def test_free_text_names_and_labels_are_stored_only_sealed(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """Display names, the actor source and the target label never sit in plaintext; ids and environment do."""
    event = make_event(
        actor={
            "id": "u_1",
            "name": "Ada Lovelace",
            "source": "Ada's laptop",
            "ip": "192.0.2.1",
            "on_behalf_of": {"id": "u_2", "name": "Grace Hopper"},
        },
        target={"type": "doc", "id": "d_1", "label": "Ada's medical notes"},
        context={"environment": "production", "correlation_id": "c_1"},
    )
    result = post(client, headers, [event]).json()["results"][0]

    (item,) = stored_events(table, "t_a")
    stored = repr(item)
    for secret in ("Ada Lovelace", "Ada's laptop", "Grace Hopper", "Ada's medical notes", "192.0.2.1"):
        assert secret not in stored
    assert item["actor"] == {"id": "u_1", "kind": "user", "amr": [], "on_behalf_of": {"id": "u_2", "kind": "user"}}
    assert item["target"] == {"type": "doc", "id": "d_1"}
    assert item["environment"] == "production"
    record = plaintext(item)
    assert record["actor"] == {
        **event["actor"],
        "kind": "user",
        "amr": [],
        "on_behalf_of": {"id": "u_2", "kind": "user", "name": "Grace Hopper"},
    }
    assert record["target"] == event["target"]
    assert verify([record]) == result["hash"]
