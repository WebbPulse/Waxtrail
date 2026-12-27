"""`GET /v1/me` end to end over moto: the calling key, its organizations and nobody else's."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint, revoke

from waxtrail.db import repository
from waxtrail.domains.events.organizations import organization_item
from waxtrail.domains.events.store import HEAD_SK, LISTED, stream_pk
from waxtrail.domains.identity.router import INVALID_CURSOR, MAX_LIMIT
from waxtrail.settings import get_settings

from .tenants import TENANT_A, TENANT_B
from .test_events_ingest import bearer, make_event, post

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

READ = ("events:read",)


@pytest.fixture(autouse=True)
def tables(table: Table) -> None:
    """Put every table in place.

    Args:
        table: The event table, created with every other table.
    """
    _ = table


def write(client: TestClient, tenant_id: str, *organization_ids: str) -> None:
    """Write one event to each organization.

    Args:
        client: The test client.
        tenant_id: The tenant.
        *organization_ids: The organizations.
    """
    events = [make_event(organization_id=organization_id) for organization_id in organization_ids]
    assert post(client, bearer(tenant_id), events).status_code == 200


def me(client: TestClient, headers: dict[str, str], **params: str | int) -> dict[str, Any]:
    """Ask who a key is.

    Args:
        client: The test client.
        headers: The key's header.
        **params: Query parameters.

    Returns:
        The answer.
    """
    response = client.get("/v1/me", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_a_key_is_told_its_id_name_scopes_and_organizations(client: TestClient) -> None:
    """The answer holds exactly those fields, and neither the secret nor its hash."""
    write(client, TENANT_A, "ws_2", "ws_1")
    store = DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))
    minted = mint(user_id="svc", tenant_id=TENANT_A, name="Console", scopes=("org:manage", "events:read"), store=store)

    response = client.get("/v1/me", headers={"Authorization": f"Bearer {minted.plaintext}"})

    assert response.json() == {
        "key_id": minted.record.revoke_handle,
        "name": "Console",
        "scopes": ["events:read", "org:manage"],
        "organizations": ["ws_1", "ws_2"],
    }
    assert minted.plaintext not in response.text
    assert minted.record.key_hash not in response.text


def test_a_tenant_is_never_told_another_tenants_organizations(client: TestClient) -> None:
    """Each tenant sees its own organizations, even when another's cursor is replayed."""
    write(client, TENANT_A, "a_1", "a_2", "shared")
    write(client, TENANT_B, "b_1", "shared")
    cursor = me(client, bearer(TENANT_A, READ), limit=1)["next_cursor"]

    assert me(client, bearer(TENANT_A, READ))["organizations"] == ["a_1", "a_2", "shared"]
    assert me(client, bearer(TENANT_B, READ))["organizations"] == ["b_1", "shared"]
    assert me(client, bearer(TENANT_B, READ), cursor=cursor)["organizations"] == ["b_1", "shared"]


def test_pages_neither_skip_nor_repeat(client: TestClient) -> None:
    """Following the cursor lists every organization once."""
    names = [f"ws_{number}" for number in range(5)]
    write(client, TENANT_A, *names)
    headers = bearer(TENANT_A, READ)
    listed: list[str] = []
    page = me(client, headers, limit=2)
    while True:
        listed += page["organizations"]
        if "next_cursor" not in page:
            break
        page = me(client, headers, limit=2, cursor=page["next_cursor"])

    assert listed == names


def test_a_key_that_cannot_read_events_is_told_no_organizations(client: TestClient) -> None:
    """A write-only key learns who it is and nothing about the tenant's organizations."""
    write(client, TENANT_A, "ws_1")

    answer = me(client, bearer(TENANT_A))

    assert answer["scopes"] == ["events:write"]
    assert answer["organizations"] == []


def test_a_stream_older_than_the_listing_is_listed_by_its_next_event(client: TestClient, table: Table) -> None:
    """A head without the listed mark gets its organization listed on the next write."""
    write(client, TENANT_A, "ws_1")
    item = organization_item(TENANT_A, "ws_1")
    table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
    table.update_item(
        Key={"PK": stream_pk(TENANT_A, "ws_1"), "SK": HEAD_SK},
        UpdateExpression="REMOVE #listed",
        ExpressionAttributeNames={"#listed": LISTED},
    )
    headers = bearer(TENANT_A, READ)
    assert me(client, headers)["organizations"] == []

    write(client, TENANT_A, "ws_1")

    assert me(client, headers)["organizations"] == ["ws_1"]


def test_missing_unknown_and_revoked_keys_are_unauthorized(client: TestClient) -> None:
    """Only a live key is told anything."""
    store = DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))
    minted = mint(user_id="svc", tenant_id=TENANT_A, scopes=READ, store=store)
    revoke(minted.plaintext, store)

    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": f"Bearer {minted.plaintext}"}):
        assert client.get("/v1/me", headers=headers).status_code == 401


@pytest.mark.parametrize("cursor", ["!!", "bm90LWFuLW9yZw", "_w"])
def test_a_cursor_the_listing_did_not_issue_is_refused(client: TestClient, cursor: str) -> None:
    """Text that is not base64url, not an organization or not UTF-8 answers 400."""
    response = client.get("/v1/me", headers=bearer(TENANT_A, READ), params={"cursor": cursor})

    assert response.status_code == 400
    assert INVALID_CURSOR in response.text


def test_a_page_larger_than_the_most_allowed_is_refused(client: TestClient) -> None:
    """The limit is bounded."""
    response = client.get("/v1/me", headers=bearer(TENANT_A, READ), params={"limit": MAX_LIMIT + 1})

    assert response.status_code == 422
