"""Webhook destinations: managing them, queueing deliveries and making them."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

import httpx
import pytest
from boto3.dynamodb.conditions import Key
from webbpulse.http import SignatureMismatch, verify_hmac_signature
from webbpulse.http.safe_client import safe_client

from waxtrail import webhook_delivery_job, webhook_fanout_job
from waxtrail.db import repository
from waxtrail.domains.events.query import EventQuery
from waxtrail.domains.webhooks.delivery import Deliverer, DeliveryMessage, public_client, silence_request_log
from waxtrail.domains.webhooks.router import MAX_DESTINATIONS
from waxtrail.domains.webhooks.store import DestinationStore, WebhookDestination
from waxtrail.metrics import UNRECORDED_METRIC
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings
from waxtrail.webhook_delivery_job import MAX_ATTEMPTS, RETRY_DELAYS, deliver, retry_delay
from waxtrail.webhook_fanout_job import FanOut, fan_out

from .tenants import TENANT_A, TENANT_B
from .test_api_keys import admin, bearer, create, ingest, key_events, shred_tenant_key

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import httpx2
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

__all__ = ["admin"]

PUBLIC_ADDRESS: Final = "93.184.215.14"

URL: Final = "https://hooks.example.com/waxtrail?token=query-text"

QUEUE: Final = "https://sqs.us-west-2.amazonaws.com/123456789012/deliveries"

ADMIN: Final = ("org:manage", "events:write", "events:read")


class Names:
    """A resolver whose answer a test can change."""

    def __init__(self) -> None:
        """Answer with one public address."""
        self.answer = [PUBLIC_ADDRESS]

    def __call__(self, host: str, port: int) -> list[str]:
        """Resolve any name.

        Args:
            host: The name.
            port: The port.

        Returns:
            The current answer.
        """
        _ = host, port
        return self.answer


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> Names:
    """Resolve every name without a network.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The resolver.
    """
    resolver = Names()
    monkeypatch.setattr("webbpulse.http.safe_client.system_resolver", resolver)
    return resolver


class Queue:
    """A stand-in for the delivery queue."""

    def __init__(self) -> None:
        """Start empty, taking every message."""
        self.entries: list[dict[str, Any]] = []
        self.hidden: list[int] = []
        self.refuse = False

    def send_message_batch(self, *, QueueUrl: str, Entries: Sequence[Any]) -> Mapping[str, Any]:  # noqa: N803
        """Take a batch, or refuse one message of it.

        Args:
            QueueUrl: The queue.
            Entries: The messages.

        Returns:
            The SQS answer.
        """
        assert QueueUrl == QUEUE
        if self.refuse:
            return {"Failed": [{"Id": "0"}]}
        self.entries.extend(Entries)
        return {"Successful": list(Entries)}

    def change_message_visibility(self, *, QueueUrl: str, ReceiptHandle: str, VisibilityTimeout: int) -> None:  # noqa: N803
        """Remember how long a message was hidden for.

        Args:
            QueueUrl: The queue.
            ReceiptHandle: The message's receipt.
            VisibilityTimeout: For how long.
        """
        assert (QueueUrl, ReceiptHandle) == (QUEUE, "receipt")
        self.hidden.append(VisibilityTimeout)


class Receiver:
    """A stand-in for a customer's server, behind the real safe client."""

    def __init__(self, names: Names, status: int = 200) -> None:
        """Answer every request with one status.

        Args:
            names: The resolver the client uses.
            status: The status.
        """
        self.names = names
        self.status = status
        self.requests: list[httpx.Request] = []

    def _answer(self, request: httpx.Request) -> httpx.Response:
        """Keep a request and answer it.

        Args:
            request: The request.

        Returns:
            The response, whose body and redirect must never be used.
        """
        self.requests.append(request)
        return httpx.Response(self.status, text="answer-text", headers={"Location": "https://other.example.com/"})

    def client(self) -> httpx.Client:
        """Build the client of one delivery.

        Returns:
            A safe client whose connections end here.
        """
        return safe_client(resolver=self.names, transport_for_host=lambda _: httpx.MockTransport(self._answer))


def add(client: TestClient, headers: dict[str, str], url: str = URL) -> httpx2.Response:
    """Create a destination through the API.

    Args:
        client: The test client.
        headers: The admin's Authorization header.
        url: The address.

    Returns:
        The response.
    """
    return client.post("/v1/webhook-destinations", headers=headers, json={"name": "SIEM", "url": url})


def listed(client: TestClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    """List a tenant's destinations through the API.

    Args:
        client: The test client.
        headers: The admin's Authorization header.

    Returns:
        The destinations.
    """
    response = client.get("/v1/webhook-destinations", headers=headers)
    assert response.status_code == 200
    return response.json()["items"]


def record(client: TestClient, headers: dict[str, str]) -> None:
    """Record one event in `ws_1`.

    Args:
        client: The test client.
        headers: The Authorization header.
    """
    assert ingest(client, headers["Authorization"].removeprefix("Bearer ")).status_code == 200


def stream_records(table: Table, tenant_id: str, organization_id: str = "ws_1") -> list[dict[str, Any]]:
    """Build the stream records of every row under an organization's stream key.

    Args:
        table: The event table.
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        One insert per row, the ones that are not events included.
    """
    rows = table.query(KeyConditionExpression=Key("PK").eq(f"S#{tenant_id}#{organization_id}"))["Items"]
    return [
        {
            "eventName": "INSERT",
            "dynamodb": {
                "SequenceNumber": str(position),
                "Keys": {"PK": {"S": str(row["PK"])}, "SK": {"S": str(row["SK"])}},
            },
        }
        for position, row in enumerate(rows, start=1)
    ]


def queue_all(table: Table, tenant_id: str, queue: Queue) -> dict[str, list[dict[str, str]]]:
    """Run the fan-out over a tenant's `ws_1` stream.

    Args:
        table: The event table.
        tenant_id: The tenant.
        queue: The queue.

    Returns:
        What the worker reported.
    """
    worker = FanOut(DestinationStore(repository(get_settings())), queue, QUEUE)
    return fan_out({"Records": stream_records(table, tenant_id)}, worker)


def attempt(queue: Queue, client: Callable[[], httpx.Client], *, count: int = 1) -> list[dict[str, str]]:
    """Attempt every queued delivery once.

    Args:
        queue: The queue.
        client: Builds the client of a delivery.
        count: How many times each message has been received.

    Returns:
        The messages kept on the queue.
    """
    events = repository(get_settings())
    deliverer = Deliverer(DestinationStore(events), EventQuery(events, get_keyring()), get_keyring(), client=client)
    records = [
        {
            "messageId": f"message-{position}",
            "receiptHandle": "receipt",
            "attributes": {"ApproximateReceiveCount": str(count)},
            "body": entry["MessageBody"],
        }
        for position, entry in enumerate(queue.entries)
    ]
    return deliver({"Records": records}, deliverer, queue, QUEUE)["batchItemFailures"]


def test_a_destination_is_created_with_a_secret_shown_once(
    client: TestClient, admin: dict[str, str], table: Table
) -> None:
    """The listing leaves out the secret and the query string, and nothing is stored in the clear."""
    response = add(client, admin)

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    created = response.json()
    secret = created.pop("signing_secret")
    assert secret.startswith("whsec_")
    assert created["url"] == "https://hooks.example.com/waxtrail"
    assert listed(client, admin) == [created]
    stored = json.dumps(table.scan()["Items"], default=str)
    assert secret not in stored
    assert "query-text" not in stored
    [event] = [event for event in key_events(table, TENANT_A) if "webhook" in event["action"]]
    assert event["action"] == "waxtrail.webhook_destination.created"
    assert event["target"]["id"] == created["destination_id"]
    assert "hooks.example.com" in json.dumps(event, default=str)
    assert "query-text" not in json.dumps(event, default=str)


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/",
        "https://user:word@hooks.example.com/",
        "https://127.0.0.1/",
        "https://10.0.0.8/",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/",
        "https://[fd00:ec2::254]/",
        "not a url",
    ],
)
def test_an_address_off_the_public_internet_is_refused(client: TestClient, admin: dict[str, str], url: str) -> None:
    """Nothing is stored or recorded for it."""
    assert add(client, admin, url).status_code == 422
    assert listed(client, admin) == []


@pytest.mark.parametrize("answer", [["10.1.2.3"], [PUBLIC_ADDRESS, "127.0.0.1"], []])
def test_a_name_that_does_not_resolve_to_public_addresses_is_refused(
    client: TestClient, admin: dict[str, str], names: Names, answer: list[str]
) -> None:
    """One private answer among public ones is enough."""
    names.answer = answer

    assert add(client, admin).status_code == 422


def test_a_tenant_has_a_limited_number_of_destinations(client: TestClient, admin: dict[str, str]) -> None:
    """Removing one makes room for another."""
    created = [add(client, admin).json() for _ in range(MAX_DESTINATIONS)]

    assert add(client, admin).status_code == 409
    path = f"/v1/webhook-destinations/{created[0]['destination_id']}"
    assert client.delete(path, headers=admin).status_code == 204
    assert add(client, admin).status_code == 201


@pytest.mark.usefixtures("table")
def test_only_an_admin_key_manages_destinations(client: TestClient) -> None:
    """A key without `org:manage` is refused everywhere, before anything is looked up."""
    reader = bearer(TENANT_A, ("events:read", "events:write"))
    path = "/v1/webhook-destinations"

    assert add(client, reader).status_code == 403
    assert client.get(path, headers=reader).status_code == 403
    assert client.post(f"{path}/nonsense/rotate-secret", headers=reader).status_code == 403
    assert client.delete(f"{path}/nonsense", headers=reader).status_code == 403


def test_another_tenants_destination_looks_like_none(client: TestClient, admin: dict[str, str]) -> None:
    """Tenant B can neither see, re-sign nor remove tenant A's destination."""
    destination_id = add(client, admin).json()["destination_id"]
    other = bearer(TENANT_B)
    path = f"/v1/webhook-destinations/{destination_id}"

    assert listed(client, other) == []
    refused = client.delete(path, headers=other)
    assert refused.status_code == 404
    assert refused.json()["message"] == client.delete(f"{path}0", headers=other).json()["message"]
    assert client.post(f"{path}/rotate-secret", headers=other).status_code == 404
    assert len(listed(client, admin)) == 1


def test_revoking_a_key_removes_the_destinations_it_and_its_keys_created(
    client: TestClient, admin: dict[str, str], table: Table
) -> None:
    """A leaked admin key leaves no copy of the events going out."""
    leaked = create(client, admin, ADMIN).json()
    leaked_headers = {"Authorization": f"Bearer {leaked['secret']}"}
    child = create(client, leaked_headers, ADMIN).json()
    kept = add(client, admin).json()["destination_id"]
    assert add(client, leaked_headers).status_code == 201
    assert add(client, {"Authorization": f"Bearer {child['secret']}"}).status_code == 201

    assert client.delete(f"/v1/api-keys/{leaked['key_id']}", headers=admin).status_code == 204

    assert [found["destination_id"] for found in listed(client, admin)] == [kept]
    actions = [event["action"] for event in key_events(table, TENANT_A)]
    assert actions.count("waxtrail.webhook_destination.removed") == 2


def test_a_key_revoked_while_creating_leaves_no_destination(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store refuses a destination whose key was closed after the first check."""
    leaked = create(client, admin, ADMIN).json()
    store = DestinationStore.add

    def revoke_then_add(destinations: DestinationStore, destination: WebhookDestination) -> None:
        """Revoke the key just before the destination is stored."""
        assert client.delete(f"/v1/api-keys/{leaked['key_id']}", headers=admin).status_code == 204
        store(destinations, destination)

    monkeypatch.setattr(DestinationStore, "add", revoke_then_add)

    assert add(client, {"Authorization": f"Bearer {leaked['secret']}"}).status_code == 401
    assert listed(client, admin) == []


def test_a_shredded_tenant_can_still_remove_a_destination(
    client: TestClient, admin: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """The removal goes ahead unrecorded and is counted, while everything else is refused."""
    path = f"/v1/webhook-destinations/{add(client, admin).json()['destination_id']}"
    shred_tenant_key(TENANT_A)

    assert add(client, admin).status_code == 403
    assert client.get("/v1/webhook-destinations", headers=admin).status_code == 403
    assert client.post(f"{path}/rotate-secret", headers=admin).status_code == 403
    assert client.delete(path, headers=admin).status_code == 204
    assert UNRECORDED_METRIC in capsys.readouterr().out
    assert client.delete(path, headers=admin).status_code == 404


def test_an_event_is_delivered_signed_and_as_the_api_returns_it(
    client: TestClient, admin: dict[str, str], table: Table, names: Names
) -> None:
    """The body verifies with the secret and equals the event read through the API."""
    secret = add(client, admin).json()["signing_secret"]
    writer = bearer(TENANT_A, ADMIN)
    record(client, writer)
    queue, receiver = Queue(), Receiver(names)

    assert queue_all(table, TENANT_A, queue) == {"batchItemFailures": []}
    assert attempt(queue, receiver.client) == []

    [request] = receiver.requests
    assert request.headers["x-webhook-event"] == "event.recorded"
    assert request.url.query == b"token=query-text"
    signed = request.headers["x-webhook-timestamp"].encode() + b"." + request.content
    assert verify_hmac_signature(signed, request.headers["x-webhook-signature"], secret)
    from_api = client.get("/v1/events/1", params={"organization_id": "ws_1"}, headers=writer)
    assert json.loads(request.content) == from_api.json()


def test_a_rotated_secret_signs_deliveries_already_queued(
    client: TestClient, admin: dict[str, str], table: Table, names: Names
) -> None:
    """The old secret stops verifying at once and the address stays."""
    created = add(client, admin).json()
    record(client, bearer(TENANT_A, ADMIN))
    queue, receiver = Queue(), Receiver(names)
    queue_all(table, TENANT_A, queue)

    rotated = client.post(f"/v1/webhook-destinations/{created['destination_id']}/rotate-secret", headers=admin)
    attempt(queue, receiver.client)

    assert rotated.status_code == 200
    assert rotated.headers["cache-control"] == "no-store"
    [request] = receiver.requests
    signed = request.headers["x-webhook-timestamp"].encode() + b"." + request.content
    signature = request.headers["x-webhook-signature"]
    assert verify_hmac_signature(signed, signature, rotated.json()["signing_secret"])
    with pytest.raises(SignatureMismatch):
        verify_hmac_signature(signed, signature, created["signing_secret"])


def test_a_rotation_that_lost_to_another_is_refused(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its secret is never shown, since it would sign nothing."""
    path = f"/v1/webhook-destinations/{add(client, admin).json()['destination_id']}"
    reseal = DestinationStore.reseal

    def rotate_first(store: DestinationStore, destination: WebhookDestination, sealed: str) -> bool:
        """Let another rotation in just before this one is stored."""
        monkeypatch.setattr(DestinationStore, "reseal", reseal)
        assert client.post(f"{path}/rotate-secret", headers=admin).status_code == 200
        return reseal(store, destination, sealed)

    monkeypatch.setattr(DestinationStore, "reseal", rotate_first)

    refused = client.post(f"{path}/rotate-secret", headers=admin)

    assert refused.status_code == 409
    assert "whsec_" not in refused.text


def test_events_go_only_to_their_own_tenants_destinations(
    client: TestClient, admin: dict[str, str], table: Table, names: Names
) -> None:
    """Both tenants write to an organization of the same name."""
    other = bearer(TENANT_B)
    mine = add(client, admin, "https://a.example.com/").json()["destination_id"]
    theirs = add(client, other, "https://b.example.com/").json()["destination_id"]
    record(client, bearer(TENANT_A, ADMIN))
    queue, receiver = Queue(), Receiver(names)

    queue_all(table, TENANT_A, queue)

    [entry] = queue.entries
    assert entry["MessageGroupId"] == TENANT_A
    message = DeliveryMessage.model_validate_json(entry["MessageBody"])
    assert message == DeliveryMessage(tenant_id=TENANT_A, organization_id="ws_1", seq=1, destination_id=mine)
    entry["MessageBody"] = message.model_copy(update={"destination_id": theirs}).model_dump_json()
    assert attempt(queue, receiver.client) == []
    assert receiver.requests == []


def test_a_removed_destination_gets_nothing_already_queued(
    client: TestClient, admin: dict[str, str], table: Table, names: Names
) -> None:
    """The delivery is dropped, not retried."""
    destination_id = add(client, admin).json()["destination_id"]
    record(client, bearer(TENANT_A, ADMIN))
    queue, receiver = Queue(), Receiver(names)
    queue_all(table, TENANT_A, queue)

    client.delete(f"/v1/webhook-destinations/{destination_id}", headers=admin)

    assert attempt(queue, receiver.client) == []
    assert receiver.requests == []


def test_a_shredded_tenants_events_are_no_longer_delivered(
    client: TestClient, admin: dict[str, str], table: Table, names: Names
) -> None:
    """A delivery queued before the shred is dropped."""
    add(client, admin)
    record(client, bearer(TENANT_A, ADMIN))
    queue, receiver = Queue(), Receiver(names)
    queue_all(table, TENANT_A, queue)

    shred_tenant_key(TENANT_A)

    assert attempt(queue, receiver.client) == []
    assert receiver.requests == []


@pytest.mark.parametrize("status", [302, 404, 500])
def test_a_refused_delivery_is_kept_and_hidden_for_longer_each_time(  # noqa: PLR0913, PLR0917
    client: TestClient, admin: dict[str, str], table: Table, names: Names, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    """No redirect is followed, and the last attempt goes straight back so the queue sets it aside."""
    caplog.set_level(logging.INFO)
    silence_request_log()
    secret = add(client, admin).json()["signing_secret"]
    record(client, bearer(TENANT_A, ADMIN))
    queue, receiver = Queue(), Receiver(names, status)
    queue_all(table, TENANT_A, queue)

    kept = [attempt(queue, receiver.client, count=count) for count in range(1, MAX_ATTEMPTS + 1)]

    assert kept == [[{"itemIdentifier": "message-0"}]] * MAX_ATTEMPTS
    assert queue.hidden == [*RETRY_DELAYS, 0]
    assert {str(request.url.path) for request in receiver.requests} == {"/waxtrail"}
    logged = "\n".join(f"{line.getMessage()} {line.__dict__}" for line in caplog.records)
    for text in (secret, "query-text", "answer-text", "issue.updated", "hooks.example.com/waxtrail"):
        assert text not in logged


def test_an_address_that_turned_private_is_refused_when_sending(
    client: TestClient, admin: dict[str, str], table: Table, names: Names
) -> None:
    """The name is resolved again for each delivery, so a later change cannot reach inside."""
    add(client, admin)
    record(client, bearer(TENANT_A, ADMIN))
    queue, receiver = Queue(), Receiver(names)
    queue_all(table, TENANT_A, queue)

    names.answer = ["169.254.169.254"]

    assert attempt(queue, receiver.client) == [{"itemIdentifier": "message-0"}]
    assert attempt(queue, public_client) == [{"itemIdentifier": "message-0"}]
    assert receiver.requests == []


def test_the_fan_out_resumes_from_the_first_record_it_could_not_queue(
    client: TestClient, admin: dict[str, str], table: Table
) -> None:
    """Rows that are not new events are passed over."""
    add(client, admin)
    record(client, bearer(TENANT_A, ADMIN))
    queue = Queue()
    queue.refuse = True
    records = stream_records(table, TENANT_A)
    first = next(row for row in records if row["dynamodb"]["Keys"]["SK"]["S"].startswith("E#"))

    failed = queue_all(table, TENANT_A, queue)

    assert failed == {"batchItemFailures": [{"itemIdentifier": first["dynamodb"]["SequenceNumber"]}]}
    assert webhook_fanout_job.new_event({**first, "eventName": "MODIFY"}) is None


def test_a_message_that_cannot_be_read_is_kept_for_the_dead_letter_queue(names: Names) -> None:
    """Even when the queue refuses to change how long it is hidden."""

    class Refusing(Queue):
        """A queue that hides nothing."""

        def change_message_visibility(self, *, QueueUrl: str, ReceiptHandle: str, VisibilityTimeout: int) -> None:  # noqa: N803
            """Refuse the call.

            Args:
                QueueUrl: The queue.
                ReceiptHandle: The message's receipt.
                VisibilityTimeout: For how long.

            Raises:
                RuntimeError: Always.
            """
            _ = QueueUrl, ReceiptHandle, VisibilityTimeout
            raise RuntimeError

    queue = Refusing()
    queue.entries = [{"MessageBody": "{}"}]

    assert attempt(queue, Receiver(names).client) == [{"itemIdentifier": "message-0"}]


def test_retry_delays_fit_what_sqs_allows() -> None:
    """No wait passes twelve hours, and the last attempt waits for nothing."""
    assert max(RETRY_DELAYS) < 12 * 3600
    assert retry_delay(MAX_ATTEMPTS) == 0


@pytest.mark.parametrize("handler", [webhook_fanout_job.handler, webhook_delivery_job.handler])
def test_a_worker_without_a_queue_refuses_to_run(
    handler: Callable[[Mapping[str, Any], object], object],
) -> None:
    """A missing setting fails loudly instead of losing deliveries."""
    with pytest.raises(RuntimeError, match="WEBHOOK_QUEUE_URL"):
        handler({"Records": []}, None)


def test_destination_times_are_utc(client: TestClient, admin: dict[str, str]) -> None:
    """The creation time carries its offset."""
    created_at = datetime.fromisoformat(add(client, admin).json()["created_at"])

    assert created_at.tzinfo is not None
    assert abs((datetime.now(UTC) - created_at).total_seconds()) < 60
