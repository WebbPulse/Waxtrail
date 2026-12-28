"""`POST /v1/events` end to end over moto: auth, validation, idempotency and isolation."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError, ReadTimeoutError
from webbpulse.dynamodb import Repository, TransactionCanceled
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint, revoke

from waxtrail.db import CORRELATION_PK, TABLE, repository
from waxtrail.domains.events.router import TENANT_SHREDDED
from waxtrail.domains.events.schema import validate_event
from waxtrail.domains.events.store import (
    CHUNK_SIZE,
    EVENT_PURPOSE,
    MAX_HEAD_ATTEMPTS,
    EventStore,
    StreamHead,
    event_bindings,
    head_item,
    open_record,
    read_head,
    stream_pk,
)
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings, reset_settings_cache

from .tenants import TENANT_A, TENANT_B

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import httpx2
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

    from waxtrail.domains.events.schema import ValidatedEvent


def bearer(tenant_id: str, scopes: tuple[str, ...] = ("events:write",)) -> dict[str, str]:
    """Mint a stored key for a tenant and return the header that presents it.

    Args:
        tenant_id: The tenant the key belongs to.
        scopes: The key's scopes.

    Returns:
        The Authorization header.
    """
    store = DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))
    minted = mint(user_id=f"svc-{tenant_id}", tenant_id=tenant_id, scopes=scopes, kind="service", store=store)
    return {"Authorization": f"Bearer {minted.plaintext}"}


def opened(item: Mapping[str, Any]) -> dict[str, Any]:
    """Rebuild a stored event's plaintext record by opening its sealed fields.

    Args:
        item: The stored event item.

    Returns:
        The plaintext record.
    """
    plaintext = get_keyring().decrypt(
        str(item["tenant_id"]),
        str(item["sealed"]),
        purpose=EVENT_PURPOSE,
        bindings=event_bindings(str(item["PK"]), int(item["seq"])),
    )
    return open_record(item, plaintext)


def make_event(**overrides: object) -> dict[str, Any]:
    """Build a valid event occurring a minute ago, with fields replaced or added.

    Args:
        **overrides: Fields to set on the event.

    Returns:
        The raw event.
    """
    event: dict[str, Any] = {
        "organization_id": "ws_1",
        "action": "issue.updated",
        "occurred_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        "actor": {"id": "usr_1"},
    }
    event.update(overrides)
    return event


def stream_items(table: Table, tenant_id: str, organization_id: str = "ws_1") -> list[dict[str, Any]]:
    """Read every event item of one stream, in sequence order.

    Args:
        table: The event table.
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        The stream's event items, without its head.
    """
    response = table.query(
        KeyConditionExpression=Key("PK").eq(stream_pk(tenant_id, organization_id)) & Key("SK").begins_with("E#")
    )
    return list(response["Items"])


@pytest.fixture
def headers(table: Table) -> dict[str, str]:
    """Present a write key for tenant `TENANT_A`, with the tables in place.

    Args:
        table: The event table, created with every other table.

    Returns:
        The Authorization header.
    """
    _ = table
    return bearer(TENANT_A)


def post(client: TestClient, headers: Mapping[str, str], events: Sequence[object]) -> httpx2.Response:
    """Post a batch.

    Args:
        client: The test client.
        headers: Request headers.
        events: The events.

    Returns:
        The response.
    """
    return client.post("/v1/events", headers=dict(headers), json={"events": list(events)})


def test_valid_batch_stores_every_event_and_returns_ids(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """Every event is created, with an id and its stream sequence, and stored once."""
    response = post(client, headers, [make_event(), make_event(action="issue.created")])

    assert response.status_code == 200
    results = response.json()["results"]
    assert [(result["index"], result["status"], result["seq"]) for result in results] == [
        (0, "created", 1),
        (1, "created", 2),
    ]
    stored = stream_items(table, TENANT_A)
    assert [item["id"] for item in stored] == [result["id"] for result in results]
    assert stored[0]["tenant_id"] == TENANT_A
    assert stored[0]["schema_version"] == 1


def test_invalid_event_is_reported_and_nothing_of_it_is_stored(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """An invalid event gets field-level errors while its neighbours are stored."""
    response = post(client, headers, [make_event(), make_event(action="Nope"), make_event()])

    assert response.status_code == 200
    results = response.json()["results"]
    assert [result["status"] for result in results] == ["created", "invalid", "created"]
    assert results[1]["errors"][0]["loc"] == ["action"]
    assert "id" not in results[1]
    assert len(stream_items(table, TENANT_A)) == 2


def test_batch_where_every_event_is_invalid_answers_422(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """With nothing to store the status is 422, and the body still has a result per event."""
    response = post(client, headers, [make_event(action="x"), {"nope": 1}])

    assert response.status_code == 422
    assert [result["status"] for result in response.json()["results"]] == ["invalid", "invalid"]
    assert stream_items(table, TENANT_A) == []


def test_too_large_event_is_rejected_naming_the_field(client: TestClient, headers: dict[str, str]) -> None:
    """A context over 2 KB comes back `too_large` at `context`."""
    response = post(client, headers, [make_event(context={"note": "x" * 3000})])

    assert response.json()["results"][0]["errors"] == [
        {"loc": ["context"], "code": "too_large", "msg": "The context is over 2048 bytes."}
    ]


def test_resending_an_idempotency_key_stores_no_duplicate(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """A replay answers `duplicate` with the stored event's id and sequence."""
    first = post(client, headers, [make_event(idempotency_key="evt-1")]).json()["results"][0]
    second = post(client, headers, [make_event(idempotency_key="evt-1"), make_event()]).json()["results"]

    assert second[0] == {
        "index": 0,
        "status": "duplicate",
        "id": first["id"],
        "seq": first["seq"],
        "hash": first["hash"],
    }
    assert second[1]["status"] == "created"
    assert second[1]["seq"] == 2
    assert len(stream_items(table, TENANT_A)) == 2


def test_repeated_key_inside_one_batch_is_stored_once(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """The second use of a key in the same batch resolves to the first."""
    results = post(client, headers, [make_event(idempotency_key="k"), make_event(idempotency_key="k")]).json()[
        "results"
    ]

    assert results[0]["status"] == "created"
    assert results[1] == {
        "index": 1,
        "status": "duplicate",
        "id": results[0]["id"],
        "seq": results[0]["seq"],
        "hash": results[0]["hash"],
    }
    assert len(stream_items(table, TENANT_A)) == 1


def test_idempotency_key_past_its_window_stores_again(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """A marker whose TTL lapsed but is not yet swept no longer suppresses the replay."""
    post(client, headers, [make_event(idempotency_key="old")])
    table.update_item(
        Key={"PK": f"I#{TENANT_A}#ws_1#old", "SK": "I"},
        UpdateExpression="SET expires_at = :past",
        ExpressionAttributeValues={":past": 1},
    )

    result = post(client, headers, [make_event(idempotency_key="old")]).json()["results"][0]

    assert result["status"] == "created"
    assert result["seq"] == 2


def test_key_for_tenant_a_cannot_write_to_tenant_b(client: TestClient, table: Table, headers: dict[str, str]) -> None:
    """The tenant comes from the key: naming another tenant in the body is refused."""
    response = post(client, headers, [make_event(tenant_id=TENANT_B), make_event()])

    results = response.json()["results"]
    assert results[0]["status"] == "invalid"
    assert results[0]["errors"][0]["loc"] == ["tenant_id"]
    assert len(stream_items(table, TENANT_A)) == 1
    assert stream_items(table, TENANT_B) == []


def test_tenants_share_no_streams_or_idempotency_keys(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """The same organization and key under two tenants are two separate events."""
    other = bearer(TENANT_B)
    event = make_event(idempotency_key="same")

    a = post(client, headers, [event]).json()["results"][0]
    b = post(client, other, [event]).json()["results"][0]

    assert (a["status"], b["status"]) == ("created", "created")
    assert a["id"] != b["id"]
    assert len(stream_items(table, TENANT_A)) == 1
    assert len(stream_items(table, TENANT_B)) == 1


def test_streams_are_sequenced_per_organization(client: TestClient, headers: dict[str, str]) -> None:
    """Each organization has its own sequence starting at 1."""
    results = post(
        client, headers, [make_event(), make_event(organization_id="ws_2"), make_event(), make_event()]
    ).json()["results"]

    assert [result["seq"] for result in results] == [1, 1, 2, 3]


def test_a_full_batch_spans_several_transactions_in_order(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """One hundred keyed events in one stream are sequenced 1 to 100 in request order."""
    events = [make_event(idempotency_key=f"e{n}") for n in range(100)]

    results = post(client, headers, events).json()["results"]

    assert [result["seq"] for result in results] == list(range(1, 101))
    assert len(stream_items(table, TENANT_A)) == 100


def test_correlation_index_is_written_only_when_the_event_carries_an_id(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """`by_correlation` stays sparse."""
    post(client, headers, [make_event(context={"correlation_id": "turn-1"}), make_event()])

    first, second = stream_items(table, TENANT_A)
    assert first[CORRELATION_PK] == f"C#{TENANT_A}#ws_1#turn-1"
    assert CORRELATION_PK not in second


def test_unknown_actor_kind_is_created_with_a_warning(client: TestClient, headers: dict[str, str]) -> None:
    """An open-set actor kind is stored, and its result says so."""
    result = post(client, headers, [make_event(actor={"id": "x", "kind": "jira"})]).json()["results"][0]

    assert result["status"] == "created"
    assert result["warnings"][0]["code"] == "unknown_actor_kind"


@pytest.mark.usefixtures("table")
def test_missing_or_unknown_key_is_unauthorized(client: TestClient) -> None:
    """No key, a malformed key and an unknown key all answer 401."""
    assert post(client, {}, [make_event()]).status_code == 401
    assert post(client, {"Authorization": "Bearer nope"}, [make_event()]).status_code == 401
    assert post(client, {"Authorization": "Bearer wpk_unknown"}, [make_event()]).status_code == 401


def test_revoked_key_is_unauthorized(client: TestClient, headers: dict[str, str]) -> None:
    """A revoked key stops working at once."""
    revoke(
        headers["Authorization"].removeprefix("Bearer "), DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))
    )

    assert post(client, headers, [make_event()]).status_code == 401


@pytest.mark.usefixtures("table")
def test_key_without_write_scope_is_forbidden(client: TestClient) -> None:
    """A read-only key cannot ingest."""
    assert post(client, bearer(TENANT_A, ("events:read",)), [make_event()]).status_code == 403


@pytest.mark.usefixtures("table", "unreachable_rate_limits")
def test_events_are_recorded_when_the_rate_limit_cannot_be_counted(client: TestClient, headers: dict[str, str]) -> None:
    """An event refused here might never be sent again, so an outage of the counter does not lose it."""
    response = post(client, headers, [make_event()])

    assert response.status_code == 200
    assert response.json()["results"][0]["status"] == "created"


def test_tenant_over_its_rate_limit_is_refused(
    client: TestClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second request in a window of one answers 429 with Retry-After."""
    monkeypatch.setenv("INGEST_RATE_LIMIT", "1")
    reset_settings_cache()

    assert post(client, headers, [make_event()]).status_code == 200
    refused = post(client, headers, [make_event()])

    assert refused.status_code == 429
    assert "retry-after" in refused.headers


@pytest.mark.parametrize(
    "body",
    [
        b'{"events": []}',
        b'{"events": {}}',
        b'{"events": [{}], "extra": 1}',
        b"[]",
        b"{not json",
        b'{"events": [{"payload": {"x": NaN}}]}',
    ],
)
def test_malformed_batches_answer_422(client: TestClient, headers: dict[str, str], body: bytes) -> None:
    """Anything but `{"events": [...]}` of valid JSON is refused as a whole."""
    response = client.post("/v1/events", headers={**headers, "Content-Type": "application/json"}, content=body)

    assert response.status_code == 422


def test_more_than_one_hundred_events_answer_422(client: TestClient, headers: dict[str, str]) -> None:
    """A batch is at most 100 events."""
    assert post(client, headers, [make_event()] * 101).status_code == 422


def test_body_over_one_mebibyte_answers_413(client: TestClient, headers: dict[str, str]) -> None:
    """The body cap is enforced before decoding."""
    body = b'{"events": [' + b" " * (1024 * 1024) + b"]}"

    response = client.post("/v1/events", headers={**headers, "Content-Type": "application/json"}, content=body)

    assert response.status_code == 413


class RacingRepository(Repository):
    """A repository where another writer always advances the stream head first."""

    def transact_write(self, actions: Sequence[Mapping[str, Any]], *, client_request_token: str | None = None) -> None:
        """Bump the head as a concurrent writer would, then run the transaction.

        Args:
            actions: The transaction's actions.
            client_request_token: The idempotency token.
        """
        current = read_head(self, TENANT_A, "ws_1")
        moved = StreamHead(seq=current.seq + 1, hash=secrets.token_hex(32))
        self.put(head_item(TENANT_A, "ws_1", moved, "2026-01-01T00:00:00.000000Z"))
        super().transact_write(actions, client_request_token=client_request_token)


@pytest.mark.usefixtures("table")
def test_a_stream_that_keeps_moving_reports_stream_busy() -> None:
    """After `MAX_HEAD_ATTEMPTS` lost races the events come back `stream_busy`, unstored."""
    settings = get_settings()
    pauses: list[float] = []
    store = EventStore(
        RacingRepository("main", prefix=settings.dynamodb_table_prefix), get_keyring(), sleep=pauses.append
    )
    received_at = datetime.now(UTC)
    validated = validate_event(make_event(), received_at=received_at)
    assert not isinstance(validated, list)
    events: list[tuple[int, ValidatedEvent]] = [(0, validated), (1, validated)]

    results = store.append_batch(TENANT_A, events, received_at=received_at)

    assert {result.status for result in results.values()} == {"stream_busy"}
    assert len(pauses) == MAX_HEAD_ATTEMPTS - 1


class ScriptedRepository(Repository):
    """A repository whose transactions fail as scripted, then run for real."""

    failures: list[Exception]
    commits_before_failing: int

    def __init__(self, failures: Sequence[Exception], *, commits_before_failing: int = 0) -> None:
        """Bind to the main table with a script of failures.

        Args:
            failures: Raised in order, one per transaction, once the commits are spent.
            commits_before_failing: How many transactions run for real before the script starts.
        """
        super().__init__(TABLE, prefix=get_settings().dynamodb_table_prefix)
        self.failures = list(failures)
        self.commits_before_failing = commits_before_failing

    def transact_write(self, actions: Sequence[Mapping[str, Any]], *, client_request_token: str | None = None) -> None:
        """Run the transaction, or raise the next scripted failure.

        Args:
            actions: The transaction's actions.
            client_request_token: The idempotency token.

        Raises:
            Exception: The next scripted failure, when one is due.
        """
        if self.commits_before_failing == 0 and self.failures:
            raise self.failures.pop(0)
        self.commits_before_failing = max(0, self.commits_before_failing - 1)
        super().transact_write(actions, client_request_token=client_request_token)


def conflict() -> TransactionCanceled:
    """Build the cancellation DynamoDB raises when another transaction holds an item.

    Returns:
        A cancellation whose head update conflicted.
    """
    return TransactionCanceled([{"Code": "None"}, {"Code": "TransactionConflict"}])


def client_error(code: str) -> ClientError:
    """Build a botocore client error with one code.

    Args:
        code: The DynamoDB error code.

    Returns:
        The error.
    """
    return ClientError({"Error": {"Code": code, "Message": code}}, "TransactWriteItems")


def validated_events(count: int) -> list[tuple[int, ValidatedEvent]]:
    """Validate `count` events for stream `TENANT_A`/`ws_1`.

    Args:
        count: How many.

    Returns:
        Each with its index.
    """
    events: list[tuple[int, ValidatedEvent]] = []
    for index in range(count):
        validated = validate_event(make_event(), received_at=datetime.now(UTC))
        assert not isinstance(validated, list)
        events.append((index, validated))
    return events


@pytest.mark.usefixtures("table")
def test_transaction_conflicts_are_retried_then_reported_busy() -> None:
    """A head conflict is a lost race: backed off, retried, then `stream_busy`, never a 500."""
    pauses: list[float] = []
    store = EventStore(
        ScriptedRepository([conflict() for _ in range(MAX_HEAD_ATTEMPTS)]), get_keyring(), sleep=pauses.append
    )

    results = store.append_batch(TENANT_A, validated_events(2), received_at=datetime.now(UTC))

    assert {result.status for result in results.values()} == {"stream_busy"}
    assert len(pauses) == MAX_HEAD_ATTEMPTS - 1


@pytest.mark.usefixtures("table")
@pytest.mark.parametrize(
    "failure",
    [conflict(), TransactionCanceled([{"Code": "ThrottlingError"}]), client_error("TransactionInProgressException")],
)
def test_a_contended_transaction_succeeds_on_retry(failure: Exception) -> None:
    """One conflict or throttle is retried against a fresh head and then commits."""
    pauses: list[float] = []
    store = EventStore(ScriptedRepository([failure]), get_keyring(), sleep=pauses.append)

    results = store.append_batch(TENANT_A, validated_events(2), received_at=datetime.now(UTC))

    assert [(result.status, result.seq) for result in results.values()] == [("created", 1), ("created", 2)]
    assert len(pauses) == 1


def test_a_failed_chunk_keeps_earlier_chunks_and_reports_the_rest_busy(table: Table) -> None:
    """A chunk that fails outright never turns committed chunks into a 500."""
    store = EventStore(
        ScriptedRepository([client_error("ValidationException")], commits_before_failing=1), get_keyring()
    )

    results = store.append_batch(TENANT_A, validated_events(CHUNK_SIZE + 5), received_at=datetime.now(UTC))

    statuses = [results[index].status for index in range(CHUNK_SIZE + 5)]
    assert statuses == ["created"] * CHUNK_SIZE + ["stream_busy"] * 5
    assert len(stream_items(table, TENANT_A)) == CHUNK_SIZE


def test_redacted_correlation_and_environment_never_reach_flat_attributes(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """Secret-shaped context values stay redacted in `context` and out of the index key and summary."""
    github_token = "ghp_" + "a" * 36
    stripe_key = "sk_live_" + "b" * 24

    post(client, headers, [make_event(context={"correlation_id": github_token, "environment": stripe_key})])

    (item,) = stream_items(table, TENANT_A)
    assert CORRELATION_PK not in item
    assert "environment" not in item
    assert "context" not in item
    assert opened(item)["context"] == {"correlation_id": "[redacted]", "environment": "[redacted]"}
    assert github_token not in str(item)
    assert stripe_key not in str(item)


@pytest.mark.parametrize(
    "number",
    [
        b"1e400",
        b"-1e400",
        b"1" * 39,
        b"1e126",
        b"1e-131",
        b"9007199254740992",
        b"-9007199254740992",
        b"9007199254740992.0",
        b"-9007199254740992.0",
        b"1e16",
        b"9.9e125",
    ],
)
def test_numbers_dynamodb_cannot_store_are_invalid_per_event(
    client: TestClient, table: Table, headers: dict[str, str], number: bytes
) -> None:
    """An unstorable number fails its own event with `invalid_number`; its neighbour is stored."""
    good = make_event()
    body = (
        b'{"events": [{"organization_id": "ws_1", "action": "issue.updated", "occurred_at": "'
        + good["occurred_at"].encode()
        + b'", "actor": {"id": "u"}, "payload": {"n": '
        + number
        + b'}}, {"organization_id": "ws_1", "action": "issue.updated", "occurred_at": "'
        + good["occurred_at"].encode()
        + b'", "actor": {"id": "u"}}]}'
    )

    response = client.post("/v1/events", headers={**headers, "Content-Type": "application/json"}, content=body)

    assert response.status_code == 200
    first, second = response.json()["results"]
    assert first["status"] == "invalid"
    assert {"loc": ["payload", "n"], "code": "invalid_number"}.items() <= first["errors"][0].items()
    assert second["status"] == "created"
    assert len(stream_items(table, TENANT_A)) == 1


def test_numbers_at_dynamodb_limits_are_stored(client: TestClient, table: Table, headers: dict[str, str]) -> None:
    """The largest safe integer, the largest float below 2**53 and 1e-130 are all storable."""
    payload = {
        "digits": 2**53 - 1,
        "negative": -(2**53 - 1),
        "large": float(2**53 - 1),
        "small": 1e-130,
        "zero": 0.0,
    }

    assert post(client, headers, [make_event(payload=payload)]).json()["results"][0]["status"] == "created"
    assert len(stream_items(table, TENANT_A)) == 1


@pytest.mark.parametrize(
    ("fragment", "loc"),
    [
        (b'"reason": "bad \\ud800 text"', ["reason"]),
        (b'"payload": {"k": ["ok", "\\udfff"]}', ["payload", "k", 1]),
        (b'"payload": {"\\ud83d": 1}', ["payload", "\\ud83d"]),
    ],
)
def test_an_unpaired_surrogate_is_invalid_not_a_server_error(
    client: TestClient, table: Table, headers: dict[str, str], fragment: bytes, loc: list[object]
) -> None:
    """A lone surrogate fails its own event with `invalid_string`; a batch of only that answers 422."""
    good = make_event()
    body = (
        b'{"events": [{"organization_id": "ws_1", "action": "issue.updated", "occurred_at": "'
        + good["occurred_at"].encode()
        + b'", "actor": {"id": "u"}, '
        + fragment
        + b"}]}"
    )

    response = client.post("/v1/events", headers={**headers, "Content-Type": "application/json"}, content=body)

    assert response.status_code == 422
    (result,) = response.json()["results"]
    assert result["errors"] == [
        {"loc": loc, "code": "invalid_string", "msg": "A string must not contain an unpaired surrogate."}
    ]
    assert stream_items(table, TENANT_A) == []


def test_a_paired_surrogate_escape_is_ordinary_text(client: TestClient, table: Table, headers: dict[str, str]) -> None:
    """An escaped surrogate pair decodes to one character and is stored."""
    good = make_event()
    body = (
        b'{"events": [{"organization_id": "ws_1", "action": "issue.updated", "occurred_at": "'
        + good["occurred_at"].encode()
        + b'", "actor": {"id": "u"}, "reason": "ok \\ud83d\\ude00"}]}'
    )

    response = client.post("/v1/events", headers={**headers, "Content-Type": "application/json"}, content=body)

    assert response.json()["results"][0]["status"] == "created"
    assert opened(stream_items(table, TENANT_A)[0])["reason"] == "ok \U0001f600"


class LostResponseRepository(Repository):
    """A repository whose first transaction commits but answers as if it failed."""

    def __init__(self, failure: Exception) -> None:
        """Bind to the main table with the error the lost response surfaces as.

        Args:
            failure: Raised once, after the first transaction commits.
        """
        super().__init__(TABLE, prefix=get_settings().dynamodb_table_prefix)
        self.failure: Exception | None = failure

    def transact_write(self, actions: Sequence[Mapping[str, Any]], *, client_request_token: str | None = None) -> None:
        """Run the transaction, then raise the pending failure once.

        Args:
            actions: The transaction's actions.
            client_request_token: The idempotency token.

        Raises:
            Exception: The lost response, on the first call.
        """
        super().transact_write(actions, client_request_token=client_request_token)
        failure, self.failure = self.failure, None
        if failure is not None:
            raise failure


@pytest.mark.parametrize(
    "failure",
    [client_error("InternalServerError"), client_error("ThrottlingException"), ReadTimeoutError(endpoint_url="x")],
)
def test_a_commit_whose_response_is_lost_is_not_written_twice(table: Table, failure: Exception) -> None:
    """A transaction that landed before its error is reported created once, never appended again."""
    pauses: list[float] = []
    store = EventStore(LostResponseRepository(failure), get_keyring(), sleep=pauses.append)

    results = store.append_batch(TENANT_A, validated_events(2), received_at=datetime.now(UTC))

    assert [(result.status, result.seq) for result in results.values()] == [("created", 1), ("created", 2)]
    items = stream_items(table, TENANT_A)
    assert [item["id"] for item in items] == [results[0].id, results[1].id]
    assert [item["hash"] for item in items] == [results[0].hash, results[1].hash]
    assert read_head(repository(get_settings()), TENANT_A, "ws_1").seq == 2
    assert pauses == []


def test_a_shredded_tenant_is_refused_with_403_and_nothing_is_stored(
    client: TestClient, table: Table, headers: dict[str, str]
) -> None:
    """Ingest after a shred answers a clear 403 instead of sealing under a freshly minted key."""
    assert post(client, headers, [make_event()]).status_code == 200
    get_keyring().shred(TENANT_A)

    response = post(client, headers, [make_event()])

    assert response.status_code == 403
    assert response.json()["message"] == TENANT_SHREDDED
    assert len(stream_items(table, TENANT_A)) == 1
