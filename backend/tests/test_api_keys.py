"""`/v1/api-keys` end to end over moto: minting, listing, revoking, isolation and audit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from boto3.dynamodb.conditions import Key
from fastapi import FastAPI
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, hash_key, mint

from waxtrail.db import repository
from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID
from waxtrail.domains.events.router import event_store
from waxtrail.domains.events.store import BUSY, EVENT_PURPOSE, EventStore, event_bindings, open_record, stream_pk
from waxtrail.keyring import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    import httpx2
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

    from waxtrail.domains.events.schema import ValidatedEvent
    from waxtrail.domains.events.store import WriteResult

ADMIN_SCOPES = ("org:manage", "events:write", "events:read")


def key_store() -> DynamoApiKeyStore:
    """Return the store over the mocked `api-keys` table.

    Returns:
        The API key store.
    """
    return DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))


def bearer(tenant_id: str, scopes: Sequence[str] = ADMIN_SCOPES) -> dict[str, str]:
    """Mint a stored key by hand, as an operator bootstraps a tenant, and present it.

    Args:
        tenant_id: The tenant the key belongs to.
        scopes: The key's scopes.

    Returns:
        The Authorization header.
    """
    minted = mint(user_id=f"svc-{tenant_id}", tenant_id=tenant_id, scopes=scopes, kind="service", store=key_store())
    return {"Authorization": f"Bearer {minted.plaintext}"}


def create(
    client: TestClient, headers: dict[str, str], scopes: Sequence[str] = ("events:write",), **extra: object
) -> httpx2.Response:
    """Mint a key through the API.

    Args:
        client: The test client.
        headers: The admin's Authorization header.
        scopes: The scopes to request.
        **extra: Further body fields.

    Returns:
        The response.
    """
    return client.post("/v1/api-keys", headers=headers, json={"name": "ingest", "scopes": list(scopes), **extra})


def ingest(client: TestClient, plaintext: str) -> httpx2.Response:
    """Post one valid event with a key.

    Args:
        client: The test client.
        plaintext: The key to present.

    Returns:
        The response.
    """
    event = {
        "organization_id": "ws_1",
        "action": "issue.updated",
        "occurred_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        "actor": {"id": "usr_1"},
    }
    return client.post("/v1/events", headers={"Authorization": f"Bearer {plaintext}"}, json={"events": [event]})


def key_events(table: Table, tenant_id: str) -> list[dict[str, Any]]:
    """Open every event Waxtrail recorded in a tenant's own key lifecycle stream.

    Args:
        table: The event table.
        tenant_id: The tenant.

    Returns:
        The opened plaintext records, in sequence order.
    """
    pk = stream_pk(tenant_id, SYSTEM_ORGANIZATION_ID)
    items = table.query(KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("E#"))["Items"]
    opened: list[dict[str, Any]] = []
    for item in items:
        plaintext = get_keyring().decrypt(
            tenant_id, str(item["sealed"]), purpose=EVENT_PURPOSE, bindings=event_bindings(pk, int(str(item["seq"])))
        )
        opened.append(open_record(item, plaintext))
    return opened


@pytest.fixture
def admin(table: Table) -> dict[str, str]:
    """Present an admin key for tenant `t_a`, with the tables in place.

    Args:
        table: The event table, created with every other table.

    Returns:
        The Authorization header.
    """
    _ = table
    return bearer("t_a")


def test_minted_key_authenticates_ingest(client: TestClient, admin: dict[str, str]) -> None:
    """A key minted through the API ingests into its tenant at once."""
    created = create(client, admin)

    assert created.status_code == 201
    response = ingest(client, created.json()["key"])
    assert response.status_code == 200
    assert response.json()["results"][0]["status"] == "created"


def test_revoked_key_gets_401_on_its_next_use(client: TestClient, admin: dict[str, str]) -> None:
    """Revocation takes effect on the very next request."""
    created = create(client, admin).json()
    assert ingest(client, created["key"]).status_code == 200

    revoked = client.delete(f"/v1/api-keys/{created['id']}", headers=admin)

    assert revoked.status_code == 204
    assert ingest(client, created["key"]).status_code == 401


def test_plaintext_is_returned_once_and_only_its_hash_is_stored(client: TestClient, admin: dict[str, str]) -> None:
    """The create response carries the plaintext; the listing and the table never do."""
    created = create(client, admin).json()
    plaintext: str = created["key"]

    listing = client.get("/v1/api-keys", headers=admin)

    assert plaintext not in listing.text
    assert hash_key(plaintext) not in listing.text
    assert {"key"} & set(listing.json()["keys"][0]) == set()
    item = repository(get_settings(), API_KEYS_TABLE).table.get_item(Key={"key_hash": hash_key(plaintext)}).get("Item")
    assert item is not None
    assert item["key_id"] == created["id"]
    assert plaintext not in repr(item)
    assert plaintext.startswith(created["prefix"])
    assert len(created["prefix"]) < len(plaintext)


def test_listing_shows_only_the_callers_tenant(client: TestClient, admin: dict[str, str]) -> None:
    """Tenant A sees its own keys, never tenant B's."""
    mine = create(client, admin).json()
    other_admin = bearer("t_b")
    theirs = create(client, other_admin).json()

    listed = {key["id"] for key in client.get("/v1/api-keys", headers=admin).json()["keys"]}

    assert mine["id"] in listed
    assert theirs["id"] not in listed


def test_tenant_cannot_revoke_another_tenants_key(client: TestClient, admin: dict[str, str]) -> None:
    """A key id from another tenant is 404, and that key keeps working."""
    theirs = create(client, bearer("t_b")).json()

    response = client.delete(f"/v1/api-keys/{theirs['id']}", headers=admin)

    assert response.status_code == 404
    assert ingest(client, theirs["key"]).status_code == 200


def test_revoking_twice_or_an_unknown_id_is_404(client: TestClient, admin: dict[str, str]) -> None:
    """Only a live key of the caller's tenant can be revoked."""
    created = create(client, admin).json()
    assert client.delete(f"/v1/api-keys/{created['id']}", headers=admin).status_code == 204

    assert client.delete(f"/v1/api-keys/{created['id']}", headers=admin).status_code == 404
    assert client.delete("/v1/api-keys/nope", headers=admin).status_code == 404


def test_listing_marks_revoked_keys(client: TestClient, admin: dict[str, str]) -> None:
    """A revoked key stays listed, with when it was revoked."""
    created = create(client, admin).json()
    client.delete(f"/v1/api-keys/{created['id']}", headers=admin)

    listed = {key["id"]: key for key in client.get("/v1/api-keys", headers=admin).json()["keys"]}

    assert listed[created["id"]]["revoked_at"]


def test_every_route_needs_a_key(client: TestClient, table: Table) -> None:
    """No credential is 401 on all three routes."""
    _ = table

    assert client.get("/v1/api-keys").status_code == 401
    assert client.post("/v1/api-keys", json={"name": "x", "scopes": ["events:write"]}).status_code == 401
    assert client.delete("/v1/api-keys/abc").status_code == 401


def test_every_route_needs_the_admin_scope(client: TestClient, table: Table) -> None:
    """A key without `org:manage` is 403 on all three routes."""
    _ = table
    writer = bearer("t_a", ("events:write",))

    assert client.get("/v1/api-keys", headers=writer).status_code == 403
    assert create(client, writer).status_code == 403
    assert client.delete("/v1/api-keys/abc", headers=writer).status_code == 403


def test_minted_key_cannot_exceed_its_minters_scopes(client: TestClient, table: Table) -> None:
    """A key is a delegation: an admin without `events:read` cannot grant it."""
    _ = table
    narrow_admin = bearer("t_a", ("org:manage", "events:write"))

    assert create(client, narrow_admin, ("events:read",)).status_code == 403
    assert create(client, narrow_admin, ("events:write",)).status_code == 201


def test_unknown_scope_and_past_expiry_are_422(client: TestClient, admin: dict[str, str]) -> None:
    """Only grantable scopes and a future expiry are accepted."""
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()

    assert create(client, admin, ("events:delete",)).status_code == 422
    assert create(client, admin, expires_at=past).status_code == 422


def test_expiry_is_kept(client: TestClient, admin: dict[str, str]) -> None:
    """A key minted with an expiry reports it."""
    expires = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0)

    created = create(client, admin, expires_at=expires.isoformat()).json()

    assert datetime.fromisoformat(created["expires_at"]) == expires


def test_create_and_revoke_are_recorded_in_the_tenants_stream(
    client: TestClient, table: Table, admin: dict[str, str]
) -> None:
    """Each change lands as a chained event in the tenant's own stream, never another's."""
    created = create(client, admin, ("events:write", "events:read")).json()
    client.delete(f"/v1/api-keys/{created['id']}", headers=admin)

    events = key_events(table, "t_a")

    assert [event["action"] for event in events] == ["waxtrail.api_key.created", "waxtrail.api_key.revoked"]
    assert all(event["target"] == {"type": "api_key", "id": created["id"], "label": "ingest"} for event in events)
    assert events[0]["payload"] == {"scopes": ["events:read", "events:write"], "expires_at": None}
    assert events[0]["actor"]["kind"] == "api_key"
    assert created["key"] not in repr(events)
    assert key_events(table, "t_b") == []


class BusyEventStore(EventStore):
    """An event store whose every stream is too contended to append to."""

    def __init__(self) -> None:
        """Hold nothing: no append ever reaches a table."""

    def append_batch(
        self,
        tenant_id: str,
        events: Sequence[tuple[int, ValidatedEvent]],
        *,
        received_at: datetime,
    ) -> dict[int, WriteResult]:
        """Answer `stream_busy` for every event.

        Args:
            tenant_id: The tenant, unused.
            events: The events, by request index.
            received_at: The arrival time, unused.

        Returns:
            `BUSY` for every index.
        """
        _ = (tenant_id, received_at)
        return {index: BUSY for index, _event in events}


def test_unrecorded_change_is_not_made(client: TestClient, admin: dict[str, str]) -> None:
    """When the audit event cannot be stored, no key is minted and none is revoked."""
    live = create(client, admin).json()
    app = client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[event_store] = BusyEventStore

    minted = create(client, admin)
    revoked = client.delete(f"/v1/api-keys/{live['id']}", headers=admin)

    app.dependency_overrides.clear()
    assert minted.status_code == 503
    assert minted.headers["Retry-After"] == "1"
    assert revoked.status_code == 503
    assert len(key_store().list_for_tenant("t_a")) == 2
    assert ingest(client, live["key"]).status_code == 200
