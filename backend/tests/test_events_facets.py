"""`GET /v1/facets` end to end over moto: what ingest records, what is read back and what it costs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from botocore.exceptions import ClientError
from webbpulse.dynamodb import Repository

from waxtrail.db import TABLE, repository
from waxtrail.domains.events import facets as facets_module
from waxtrail.domains.events.facets import FacetListing, facet_pk
from waxtrail.domains.events.query_router import TENANT_SHREDDED_QUERY
from waxtrail.domains.events.schema import ValidatedEvent, validate_event
from waxtrail.domains.events.store import EventStore
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

from .tenants import TENANT_A, TENANT_B
from .test_events_ingest import bearer, make_event, post, stream_items

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.dynamodb import Item

READ = ("events:read",)


@pytest.fixture(autouse=True)
def tables(table: Table) -> None:
    """Put every table in place.

    Args:
        table: The event table, created with every other table.
    """
    _ = table


class CountingRepository(Repository):
    """A repository that remembers every single-item write asked of it."""

    def __init__(self, failure: Exception | None = None) -> None:
        """Bind to the main table.

        Args:
            failure: Raised by every single-item write, when given.
        """
        super().__init__(TABLE, prefix=get_settings().dynamodb_table_prefix)
        self.puts: list[str] = []
        self.failure = failure

    def put(self, item: Item, *, condition: Any | None = None) -> None:
        """Count the write, then run it or fail.

        Args:
            item: The item.
            condition: Its condition.

        Raises:
            Exception: The configured failure.
        """
        self.puts.append(str(item["SK"]))
        if self.failure is not None:
            raise self.failure
        super().put(item, condition=condition)


def validated(action: str, target_type: str | None = None) -> tuple[int, ValidatedEvent]:
    """Build one validated event.

    Args:
        action: Its action.
        target_type: Its target's type, or None for no target.

    Returns:
        The event at request index 0.
    """
    target = None if target_type is None else {"type": target_type, "id": "1"}
    event = validate_event(make_event(action=action, target=target), received_at=datetime.now(UTC))
    assert isinstance(event, ValidatedEvent)
    return (0, event)


def read(client: TestClient, tenant_id: str, organization_id: str = "ws_1") -> dict[str, Any]:
    """Read an organization's facets.

    Args:
        client: The test client.
        tenant_id: The tenant whose key asks.
        organization_id: The organization.

    Returns:
        The answer.
    """
    response = client.get("/v1/facets", headers=bearer(tenant_id, READ), params={"organization_id": organization_id})
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_ingested_actions_and_target_types_are_listed_once_each(client: TestClient) -> None:
    """Every distinct value appears, sorted, and an event without a target adds only its action."""
    events = [
        make_event(action="issue.updated", target={"type": "issue", "id": "1"}),
        make_event(action="issue.updated", target={"type": "issue", "id": "2"}),
        make_event(action="doc.created", target={"type": "doc", "id": "1"}),
        make_event(action="user.signed_in", target=None),
    ]
    assert post(client, bearer(TENANT_A), events).status_code == 200

    assert read(client, TENANT_A) == {
        "organization_id": "ws_1",
        "actions": ["doc.created", "issue.updated", "user.signed_in"],
        "target_types": ["doc", "issue"],
        "truncated": False,
    }

    assert post(client, bearer(TENANT_A), [make_event(action="doc.deleted", target=None)]).status_code == 200

    assert read(client, TENANT_A)["actions"] == ["doc.created", "doc.deleted", "issue.updated", "user.signed_in"]


def test_values_stay_within_their_tenant_and_organization(client: TestClient) -> None:
    """The same organization id under another tenant, and another organization, share nothing."""
    assert post(client, bearer(TENANT_A), [make_event(action="a.only", target=None)]).status_code == 200
    assert (
        post(client, bearer(TENANT_A), [make_event(organization_id="ws_2", action="a.other", target=None)]).status_code
        == 200
    )
    assert post(client, bearer(TENANT_B), [make_event(action="b.only", target=None)]).status_code == 200

    assert read(client, TENANT_A)["actions"] == ["a.only"]
    assert read(client, TENANT_A, "ws_2")["actions"] == ["a.other"]
    assert read(client, TENANT_B)["actions"] == ["b.only"]
    assert read(client, TENANT_B, "ws_2")["actions"] == []


def test_a_recorded_value_is_not_written_again() -> None:
    """A process asks for each value once, and a new process leaves the stored item as it was."""
    repo = CountingRepository()
    store = EventStore(repo, get_keyring())
    for _ in range(3):
        store.append_batch(TENANT_A, [validated("issue.updated", "issue")], received_at=datetime.now(UTC))
    assert repo.puts == ["A#issue.updated", "T#issue"]

    key = {"PK": facet_pk(TENANT_A, "ws_1"), "SK": "A#issue.updated"}
    repo.table.put_item(Item={**key, "kept": True})
    restarted = CountingRepository()
    EventStore(restarted, get_keyring()).append_batch(
        TENANT_A, [validated("issue.updated", "issue")], received_at=datetime.now(UTC)
    )

    assert restarted.puts == ["A#issue.updated", "T#issue"]
    assert restarted.get(key) == {**key, "kept": True}


def test_a_full_memory_starts_over_and_keeps_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    """The memory of recorded values is bounded."""
    monkeypatch.setattr(facets_module, "MAX_REMEMBERED", 2)
    remembered: set[tuple[str, str]] = set()
    store = EventStore(CountingRepository(), get_keyring(), remembered=remembered)
    for number in range(5):
        store.append_batch(TENANT_A, [validated(f"issue.step_{number}")], received_at=datetime.now(UTC))

    assert len(remembered) <= 2
    listed = FacetListing(repository(get_settings()), get_keyring()).read(TENANT_A, "ws_1")
    assert listed.actions == [f"issue.step_{number}" for number in range(5)]


def test_events_are_reported_busy_when_their_values_cannot_be_recorded(table: Table) -> None:
    """A value is never lost: its events are refused for a retry, unstored, and the next try records it."""
    throttled = ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "PutItem")
    remembered: set[tuple[str, str]] = set()
    event = validated("issue.updated")

    refused = EventStore(CountingRepository(throttled), get_keyring(), remembered=remembered).append_batch(
        TENANT_A, [event], received_at=datetime.now(UTC)
    )

    assert refused[0].status == "stream_busy"
    assert stream_items(table, TENANT_A) == []
    stored = EventStore(CountingRepository(), get_keyring(), remembered=remembered).append_batch(
        TENANT_A, [event], received_at=datetime.now(UTC)
    )
    assert stored[0].status == "created"
    assert FacetListing(repository(get_settings()), get_keyring()).read(TENANT_A, "ws_1").actions == ["issue.updated"]


@pytest.mark.parametrize(("limit", "truncated"), [(2, True), (3, False)])
def test_a_list_past_its_cap_says_so(client: TestClient, limit: int, *, truncated: bool) -> None:
    """The first values are kept and `truncated` is set only when more exist."""
    names = ["a.one", "b.two", "c.three"]
    assert post(client, bearer(TENANT_A), [make_event(action=name, target=None) for name in names]).status_code == 200

    listed = FacetListing(repository(get_settings()), get_keyring()).read(TENANT_A, "ws_1", limit=limit)

    assert (listed.actions, listed.truncated) == (names[:limit], truncated)


def test_a_shredded_tenants_values_cannot_be_read_or_added(client: TestClient, table: Table) -> None:
    """After a shred the read answers 403 and a refused write records nothing."""
    assert post(client, bearer(TENANT_A), [make_event(action="a.one", target=None)]).status_code == 200
    get_keyring().shred(TENANT_A)

    assert post(client, bearer(TENANT_A), [make_event(action="b.two", target=None)]).status_code == 403
    response = client.get("/v1/facets", headers=bearer(TENANT_A, READ), params={"organization_id": "ws_1"})

    assert response.status_code == 403
    assert response.json()["message"] == TENANT_SHREDDED_QUERY
    assert "Item" not in table.get_item(Key={"PK": facet_pk(TENANT_A, "ws_1"), "SK": "A#b.two"})


def test_a_tenant_that_never_wrote_is_told_of_nothing(client: TestClient) -> None:
    """A tenant without a key of its own has empty lists, not an error."""
    assert read(client, TENANT_A) == {
        "organization_id": "ws_1",
        "actions": [],
        "target_types": [],
        "truncated": False,
    }


def test_only_a_reading_key_is_answered(client: TestClient) -> None:
    """No key answers 401, a write-only key 403 and a malformed organization 422."""
    params = {"organization_id": "ws_1"}

    assert client.get("/v1/facets", params=params).status_code == 401
    assert client.get("/v1/facets", params=params, headers=bearer(TENANT_A)).status_code == 403
    assert (
        client.get("/v1/facets", params={"organization_id": "a#b"}, headers=bearer(TENANT_A, READ)).status_code == 422
    )
