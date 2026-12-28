"""`GET /v1/events` end to end over moto: each filter, combinations, pages, isolation and integrity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from waxtrail.db import ACTOR_PK
from waxtrail.domains.events.query import EventQuery
from waxtrail.domains.events.query_router import (
    EVENT_NOT_FOUND,
    INVALID_CURSOR,
    TENANT_SHREDDED_QUERY,
    UNREADABLE_EVENT,
    event_query,
)
from waxtrail.domains.events.store import actor_partition
from waxtrail.offboarding import shred_tenant
from waxtrail.sealing import get_keyring

from .tenants import TENANT_A, TENANT_B
from .test_events_ingest import bearer, make_event, post, stream_items
from .test_events_verify import app_client, events

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx2
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

__all__ = ["app_client"]

READ = ("events:read",)

BASE = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
"""The moment the first seeded event occurred; each later one is a second after the last."""

SEEDED: tuple[tuple[str, str, tuple[str, str] | None], ...] = (
    ("usr_1", "issue.created", ("issue", "ISS-1")),
    ("usr_2", "issue.created", ("issue", "ISS-2")),
    ("usr_1", "issue.updated", ("issue", "ISS-1")),
    ("usr_1", "issue.updated", ("issue", "ISS-2")),
    ("usr_2", "issue.deleted", ("issue", "ISS-1")),
    ("usr_1", "project.created", ("project", "ISS-1")),
    ("usr_3", "member.invited", None),
)
"""Each seeded event's actor, action and target, in the order they occurred."""


@pytest.fixture
def client(app_client: TestClient) -> TestClient:
    """Serve the whole surface over the mocked tables, so a test can override the query.

    Args:
        app_client: The verify tests' client, with every table in place.

    Returns:
        The client.
    """
    return app_client


def at(position: int) -> datetime:
    """Give the moment the seeded event at `position` occurred.

    Args:
        position: The index into `SEEDED`.

    Returns:
        The moment.
    """
    return BASE + timedelta(seconds=position)


def seed(client: TestClient, tenant_id: str = TENANT_A) -> None:
    """Store every `SEEDED` event in tenant `tenant_id`'s `ws_1` stream, one batch each.

    Args:
        client: The test client.
        tenant_id: The tenant.
    """
    headers = bearer(tenant_id)
    for position, (actor, action, target) in enumerate(SEEDED):
        fields: dict[str, Any] = {"actor": {"id": actor}, "action": action, "occurred_at": at(position).isoformat()}
        if target is not None:
            fields["target"] = {"type": target[0], "id": target[1]}
        response = post(client, headers, [make_event(**fields)])
        assert response.status_code == 200, response.text


def listing(client: TestClient, tenant_id: str = TENANT_A, **params: str | int) -> httpx2.Response:
    """Call `GET /v1/events` for organization `ws_1` with a read key.

    Args:
        client: The test client.
        tenant_id: The tenant whose key is presented.
        **params: Further query parameters.

    Returns:
        The response.
    """
    return client.get("/v1/events", headers=bearer(tenant_id, READ), params={"organization_id": "ws_1", **params})


def reading(
    client: TestClient, seq: int | str, tenant_id: str = TENANT_A, organization_id: str = "ws_1"
) -> httpx2.Response:
    """Call `GET /v1/events/{seq}` with a read key.

    Args:
        client: The test client.
        seq: The sequence to read.
        tenant_id: The tenant whose key is presented.
        organization_id: The organization to read from.

    Returns:
        The response.
    """
    return client.get(f"/v1/events/{seq}", headers=bearer(tenant_id, READ), params={"organization_id": organization_id})


def positions(body: Mapping[str, Any]) -> list[int]:
    """Map a page's events back to their `SEEDED` positions, through their sequences.

    Args:
        body: The response body.

    Returns:
        The positions, in the page's order.
    """
    return [int(event["seq"]) - 1 for event in body["events"]]


def expected(**match: object) -> list[int]:
    """List the `SEEDED` positions whose fields all match, newest first.

    Args:
        **match: Any of `actor`, `action`, `target_type`, `target_id`.

    Returns:
        The positions.
    """
    found = []
    for position, (actor, action, target) in enumerate(SEEDED):
        fields = {
            "actor": actor,
            "action": action,
            "target_type": None if target is None else target[0],
            "target_id": None if target is None else target[1],
        }
        if all(fields[name] == value for name, value in match.items()):
            found.append(position)
    return sorted(found, reverse=True)


def everything(client: TestClient, **params: str | int) -> list[int]:
    """Follow `next_cursor` to the end of a listing.

    Args:
        client: The test client.
        **params: The listing's query parameters.

    Returns:
        Every position listed, in order across pages.
    """
    found: list[int] = []
    cursor: str | None = None
    for _ in range(50):
        response = listing(client, **params, **({} if cursor is None else {"cursor": cursor}))
        assert response.status_code == 200, response.text
        body = response.json()
        found.extend(positions(body))
        cursor = body.get("next_cursor")
        if cursor is None:
            return found
    pytest.fail("the listing never ended")


def use_query(client: TestClient, query: EventQuery) -> None:
    """Serve `GET /v1/events` with a given query.

    Args:
        client: The test client.
        query: The query to use.
    """
    app: Any = client.app
    app.dependency_overrides[event_query] = lambda: query


def test_listing_returns_every_event_newest_first_as_recorded(client: TestClient) -> None:
    """With no filter, every event of the organization comes back whole, newest first."""
    seed(client)

    body = listing(client).json()

    assert positions(body) == expected()
    newest = body["events"][0]
    assert newest["actor"]["id"] == "usr_3"
    assert newest["action"] == "member.invited"
    assert isinstance(newest["hash"], str)
    assert "next_cursor" not in body


@pytest.mark.parametrize(
    ("params", "match"),
    [
        ({"actor": "usr_1"}, {"actor": "usr_1"}),
        ({"action": "issue.created"}, {"action": "issue.created"}),
        ({"target_type": "issue", "target_id": "ISS-1"}, {"target_type": "issue", "target_id": "ISS-1"}),
        ({"target_type": "project"}, {"target_type": "project"}),
    ],
)
def test_each_filter_returns_only_matching_events(
    client: TestClient, params: dict[str, str], match: dict[str, str]
) -> None:
    """Each filter alone returns exactly its events, newest first."""
    seed(client)

    assert positions(listing(client, **params).json()) == expected(**match)


def test_a_target_is_its_type_and_id_together(client: TestClient) -> None:
    """The same id under another type is a different target."""
    seed(client)

    body = listing(client, target_type="project", target_id="ISS-1").json()

    assert positions(body) == [5]


@pytest.mark.parametrize(
    "match",
    [
        {"actor": "usr_1", "action": "issue.updated"},
        {"actor": "usr_1", "target_type": "issue", "target_id": "ISS-1"},
        {"action": "issue.created", "target_type": "issue"},
        {"actor": "usr_2", "action": "issue.deleted", "target_type": "issue", "target_id": "ISS-1"},
        {"actor": "usr_3", "action": "issue.created"},
    ],
)
def test_combined_filters_return_only_events_matching_all(client: TestClient, match: dict[str, str]) -> None:
    """Filters combine with AND, whichever index the query reads."""
    seed(client)

    assert positions(listing(client, **match).json()) == expected(**match)


def test_a_time_range_includes_from_and_excludes_to(client: TestClient) -> None:
    """`from` is inclusive and `to` exclusive, alone or with other filters."""
    seed(client)

    assert positions(listing(client, **{"from": at(2).isoformat(), "to": at(5).isoformat()}).json()) == [4, 3, 2]
    assert positions(listing(client, **{"from": at(5).isoformat()}).json()) == [6, 5]
    assert positions(listing(client, to=at(1).isoformat()).json()) == [0]
    assert positions(listing(client, actor="usr_1", **{"from": at(2).isoformat()}).json()) == [5, 3, 2]


def test_pages_neither_skip_nor_repeat(client: TestClient) -> None:
    """Following the cursor a page at a time lists exactly what one page would."""
    seed(client)

    assert everything(client, limit=2) == expected()
    assert everything(client, limit=1, actor="usr_1") == expected(actor="usr_1")
    assert everything(client, limit=2, action="issue.updated", target_type="issue") == expected(
        action="issue.updated", target_type="issue"
    )


def test_a_page_that_runs_out_of_read_budget_resumes_where_it_stopped(client: TestClient) -> None:
    """A sparse filter over a long index returns short pages with cursors, and still misses nothing."""
    seed(client)
    use_query(client, EventQuery(events(), get_keyring(), read_budget=1))

    first = listing(client, limit=5, target_type="project").json()

    assert first["events"] == []
    assert "next_cursor" in first
    assert everything(client, limit=5, target_type="project") == expected(target_type="project")
    assert everything(client, limit=3, actor="usr_2", target_type="issue") == expected(
        actor="usr_2", target_type="issue"
    )


def test_a_tenant_never_reads_another_tenants_events(client: TestClient) -> None:
    """The same organization id under another tenant is another log, and cursors do not cross."""
    seed(client, TENANT_A)
    seed(client, TENANT_B)
    post(client, bearer(TENANT_B), [make_event(actor={"id": "usr_9"}, occurred_at=at(3).isoformat())])

    mine = listing(client, TENANT_A, limit=2).json()
    theirs = listing(client, TENANT_B, actor="usr_9").json()
    crossed = listing(client, TENANT_B, limit=2, cursor=mine["next_cursor"])

    assert listing(client, TENANT_A, actor="usr_9").json()["events"] == []
    assert {event["tenant_id"] for event in listing(client, TENANT_A).json()["events"]} == {TENANT_A}
    assert [event["actor"]["id"] for event in theirs["events"]] == ["usr_9"]
    assert crossed.status_code == 400
    assert crossed.json()["message"] == INVALID_CURSOR


def test_a_cursor_only_continues_the_listing_it_came_from(client: TestClient) -> None:
    """A cursor sent with other filters, or a made-up one, is refused rather than misread."""
    seed(client)
    cursor = listing(client, limit=1, actor="usr_1").json()["next_cursor"]

    other_filter = listing(client, limit=1, actor="usr_2", cursor=cursor)
    other_range = listing(client, limit=1, actor="usr_1", cursor=cursor, **{"from": at(0).isoformat()})
    garbage = listing(client, cursor="not-a-cursor")

    assert [response.status_code for response in (other_filter, other_range, garbage)] == [400, 400, 400]


def test_one_event_reads_like_its_row_in_the_list(client: TestClient) -> None:
    """Every sequence answers exactly the event the list returns, chain hashes included."""
    seed(client)
    listed = listing(client).json()["events"]

    read = [reading(client, event["seq"]) for event in listed]

    assert len(listed) == len(SEEDED)
    assert [response.status_code for response in read] == [200] * len(listed)
    assert [response.json() for response in read] == listed
    assert {"seq", "prev_hash", "hash"} <= read[0].json().keys()


def test_a_missing_event_is_not_found(client: TestClient) -> None:
    """A sequence past the end, another organization's or another tenant's is the same 404."""
    seed(client)

    missing = [
        reading(client, len(SEEDED) + 1),
        reading(client, 1, organization_id="ws_2"),
        reading(client, 1, tenant_id=TENANT_B),
    ]

    assert [response.status_code for response in missing] == [404, 404, 404]
    assert {response.json()["message"] for response in missing} == {EVENT_NOT_FOUND}


@pytest.mark.parametrize("seq", [0, -1, "first", 2**53])
def test_a_malformed_sequence_is_refused(client: TestClient, seq: int | str) -> None:
    """A sequence that no stream can hold is a 422."""
    assert reading(client, seq).status_code == 422


def test_reading_one_event_needs_the_read_scope(client: TestClient) -> None:
    """A write-only key is refused, and so is no key at all."""
    params = {"organization_id": "ws_1"}

    assert client.get("/v1/events/1", headers=bearer(TENANT_A), params=params).status_code == 403
    assert client.get("/v1/events/1", params=params).status_code == 401


def test_a_forged_event_is_caught_when_read_alone(client: TestClient, table: Table) -> None:
    """An event whose index key was changed fails its integrity check, and its neighbours still read."""
    seed(client)
    item = next(item for item in stream_items(table, TENANT_A) if int(item["seq"]) == 1)
    table.update_item(
        Key={"PK": item["PK"], "SK": item["SK"]},
        UpdateExpression="SET #a = :a",
        ExpressionAttributeNames={"#a": ACTOR_PK},
        ExpressionAttributeValues={":a": actor_partition(TENANT_A, "ws_1", "usr_3")},
    )

    forged = reading(client, 1)

    assert forged.status_code == 409
    assert forged.json()["message"] == UNREADABLE_EVENT
    assert reading(client, 2).status_code == 200


def test_a_shredded_tenants_event_cannot_be_read(client: TestClient) -> None:
    """Once a tenant's key is destroyed a single event is refused like the list."""
    seed(client)
    shred_tenant(get_keyring(), events(), TENANT_A)

    response = reading(client, 1)

    assert response.status_code == 403
    assert response.json()["message"] == TENANT_SHREDDED_QUERY


def test_a_forged_index_entry_is_caught_not_returned(client: TestClient, table: Table) -> None:
    """An event whose index key was moved to another actor fails its integrity check."""
    seed(client)
    item = next(item for item in stream_items(table, TENANT_A) if int(item["seq"]) == 1)
    table.update_item(
        Key={"PK": item["PK"], "SK": item["SK"]},
        UpdateExpression="SET #a = :a",
        ExpressionAttributeNames={"#a": ACTOR_PK},
        ExpressionAttributeValues={":a": actor_partition(TENANT_A, "ws_1", "usr_3")},
    )

    response = listing(client, actor="usr_3")

    assert response.status_code == 409
    assert response.json()["message"] == UNREADABLE_EVENT


def test_listing_needs_the_read_scope(client: TestClient) -> None:
    """A write-only key is refused, and so is no key at all."""
    write_only = client.get("/v1/events", headers=bearer(TENANT_A), params={"organization_id": "ws_1"})
    anonymous = client.get("/v1/events", params={"organization_id": "ws_1"})

    assert write_only.status_code == 403
    assert anonymous.status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"target_id": "ISS-1"},
        {"from": "2026-01-02T00:00:00+00:00", "to": "2026-01-01T00:00:00+00:00"},
        {"from": "2026-01-01T00:00:00+00:00", "to": "2026-01-01T00:00:00+00:00"},
        {"from": "2026-01-01T00:00:00"},
        {"limit": 0},
        {"limit": 101},
        {"target_type": "a#b"},
    ],
)
def test_malformed_filters_are_refused(client: TestClient, params: dict[str, str | int]) -> None:
    """A target id without a type, an empty or naive time range, or a bad limit is a 422."""
    response = client.get("/v1/events", headers=bearer(TENANT_A, READ), params={"organization_id": "ws_1", **params})

    assert response.status_code == 422


def test_a_shredded_tenant_cannot_be_listed(client: TestClient) -> None:
    """Once a tenant's key is destroyed its events cannot be read, and the API says why."""
    seed(client)
    shred_tenant(get_keyring(), events(), TENANT_A)

    response = listing(client)

    assert response.status_code == 403
    assert response.json()["message"] == TENANT_SHREDDED_QUERY


@pytest.mark.parametrize(
    "match",
    [
        {},
        {"actor": "usr_1"},
        {"action": "issue.updated"},
        {"target_type": "issue", "target_id": "ISS-1"},
        {"target_type": "issue"},
        {"actor": "usr_1", "action": "issue.updated"},
        {"actor": "usr_nobody"},
    ],
)
def test_the_total_counts_every_matching_event_not_just_the_page(client: TestClient, match: dict[str, str]) -> None:
    """The total is exact for any filter set and does not depend on the page's size."""
    seed(client)

    body = listing(client, limit=1, include_total="true", **match).json()

    assert body["total"] == len(everything(client, **match))
    assert body["total_is_lower_bound"] is False


def test_the_total_of_a_time_range_counts_only_that_range(client: TestClient) -> None:
    """A listing narrowed only by time counts from its start and up to, not including, its end."""
    seed(client)
    window = {"from": at(2).isoformat(), "to": at(5).isoformat()}

    body = listing(client, limit=1, include_total="true", **window).json()

    assert (body["total"], body["total_is_lower_bound"]) == (3, False)


def test_a_count_that_runs_out_of_budget_says_it_is_a_lower_bound(client: TestClient) -> None:
    """A capped count answers what it proved and flags that there may be more."""
    seed(client)
    use_query(client, EventQuery(events(), get_keyring(), count_page_budget=2, count_page_size=2))

    body = listing(client, include_total="true").json()

    assert (body["total"], body["total_is_lower_bound"]) == (4, True)


def test_the_total_is_left_out_unless_asked_for(client: TestClient) -> None:
    """The plain listing neither counts nor mentions a total."""
    seed(client)

    body = listing(client).json()

    assert "total" not in body
    assert "total_is_lower_bound" not in body


def test_the_total_never_counts_another_tenants_events(client: TestClient) -> None:
    """A tenant with no events counts none, whatever another tenant holds in the same organization id."""
    seed(client, TENANT_A)

    body = listing(client, TENANT_B, include_total="true").json()

    assert (body["events"], body["total"]) == ([], 0)


def test_a_shredded_tenants_matches_cannot_be_counted(client: TestClient) -> None:
    """A filter that lists nothing still refuses to count once the tenant's key is destroyed."""
    seed(client)
    shred_tenant(get_keyring(), events(), TENANT_A)

    response = listing(client, actor="usr_nobody", include_total="true")

    assert response.status_code == 403
    assert response.json()["message"] == TENANT_SHREDDED_QUERY
