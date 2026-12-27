"""`/v1/api-keys` end to end over moto: minting, listing, rotating, revoking, isolation and audit."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from boto3.dynamodb.conditions import Key
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, hash_key, mint
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID
from waxtrail.domains.api_keys.router import UNRECORDED_METRIC
from waxtrail.domains.events.store import BUSY, EVENT_PURPOSE, EventStore, event_bindings, open_record, stream_pk
from waxtrail.sealing import UnreadableTenantKeyError, get_keyring, reset_keyring_cache
from waxtrail.settings import get_settings

from .tenants import TENANT_A, TENANT_B

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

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
    """Present an admin key for tenant `TENANT_A`, with the tables in place.

    Args:
        table: The event table, created with every other table.

    Returns:
        The Authorization header.
    """
    _ = table
    return bearer(TENANT_A)


def test_minted_key_authenticates_ingest(client: TestClient, admin: dict[str, str]) -> None:
    """A key minted through the API ingests into its tenant at once."""
    created = create(client, admin)

    assert created.status_code == 201
    response = ingest(client, created.json()["secret"])
    assert response.status_code == 200
    assert response.json()["results"][0]["status"] == "created"


def test_revoked_key_gets_401_on_its_next_use(client: TestClient, admin: dict[str, str]) -> None:
    """Revocation takes effect on the very next request."""
    created = create(client, admin).json()
    assert ingest(client, created["secret"]).status_code == 200

    revoked = client.delete(f"/v1/api-keys/{created['key_id']}", headers=admin)

    assert revoked.status_code == 204
    assert ingest(client, created["secret"]).status_code == 401


def test_plaintext_is_returned_once_and_only_its_hash_is_stored(client: TestClient, admin: dict[str, str]) -> None:
    """The create response carries the plaintext; the listing and the table never do."""
    created = create(client, admin).json()
    plaintext: str = created["secret"]

    listing = client.get("/v1/api-keys", headers=admin)

    assert plaintext not in listing.text
    assert hash_key(plaintext) not in listing.text
    assert {"secret", "key_hash"} & set(listing.json()["items"][0]) == set()
    item = repository(get_settings(), API_KEYS_TABLE).table.get_item(Key={"key_hash": hash_key(plaintext)}).get("Item")
    assert item is not None
    assert item["key_id"] == created["key_id"]
    assert plaintext not in repr(item)
    assert plaintext.startswith(created["prefix"])
    assert len(created["prefix"]) < len(plaintext)


def test_listing_shows_only_the_callers_tenant(client: TestClient, admin: dict[str, str]) -> None:
    """Tenant A sees its own keys, never tenant B's."""
    mine = create(client, admin).json()
    other_admin = bearer(TENANT_B)
    theirs = create(client, other_admin).json()

    listed = {key["key_id"] for key in client.get("/v1/api-keys", headers=admin).json()["items"]}

    assert mine["key_id"] in listed
    assert theirs["key_id"] not in listed


def test_tenant_cannot_revoke_another_tenants_key(client: TestClient, admin: dict[str, str]) -> None:
    """A key id from another tenant is 404, and that key keeps working."""
    theirs = create(client, bearer(TENANT_B)).json()

    response = client.delete(f"/v1/api-keys/{theirs['key_id']}", headers=admin)

    assert response.status_code == 404
    assert ingest(client, theirs["secret"]).status_code == 200


def test_revoking_twice_or_an_unknown_id_is_404(client: TestClient, admin: dict[str, str]) -> None:
    """Only a live key of the caller's tenant can be revoked."""
    created = create(client, admin).json()
    assert client.delete(f"/v1/api-keys/{created['key_id']}", headers=admin).status_code == 204

    assert client.delete(f"/v1/api-keys/{created['key_id']}", headers=admin).status_code == 404
    assert client.delete("/v1/api-keys/nope", headers=admin).status_code == 404


def test_listing_marks_revoked_keys(client: TestClient, admin: dict[str, str]) -> None:
    """A revoked key stays listed, with when it was revoked."""
    created = create(client, admin).json()
    client.delete(f"/v1/api-keys/{created['key_id']}", headers=admin)

    listed = {key["key_id"]: key for key in client.get("/v1/api-keys", headers=admin).json()["items"]}

    assert listed[created["key_id"]]["revoked_at"]


def test_listing_pages_with_a_cursor(client: TestClient, admin: dict[str, str]) -> None:
    """A limited listing answers one page and a cursor that reads on to the rest of the tenant."""
    created = {create(client, admin).json()["key_id"] for _ in range(2)}

    first = client.get("/v1/api-keys", headers=admin, params={"limit": 1}).json()
    rest = client.get("/v1/api-keys", headers=admin, params={"cursor": first["next_cursor"]}).json()

    assert len(first["items"]) == 1
    assert first["next_cursor"]
    assert created <= {key["key_id"] for key in first["items"] + rest["items"]}


def test_listing_refuses_another_tenants_cursor(client: TestClient, admin: dict[str, str]) -> None:
    """A cursor minted for one tenant is a 422 for another, never a page of the first tenant's keys."""
    other_admin = bearer(TENANT_B)
    for _ in range(2):
        create(client, other_admin)
    cursor = client.get("/v1/api-keys", headers=other_admin, params={"limit": 1}).json()["next_cursor"]

    response = client.get("/v1/api-keys", headers=admin, params={"cursor": cursor})

    assert response.status_code == 422


def test_every_route_needs_a_key(client: TestClient, table: Table) -> None:
    """No credential is 401 on every route."""
    _ = table

    assert client.get("/v1/api-keys").status_code == 401
    assert client.post("/v1/api-keys", json={"name": "x", "scopes": ["events:write"]}).status_code == 401
    assert client.delete("/v1/api-keys/abc").status_code == 401
    assert client.post("/v1/api-keys/abc/rotate").status_code == 401


def test_every_route_needs_the_admin_scope(client: TestClient, table: Table) -> None:
    """A key without `org:manage` is 403 on every route."""
    _ = table
    writer = bearer(TENANT_A, ("events:write",))

    assert client.get("/v1/api-keys", headers=writer).status_code == 403
    assert create(client, writer).status_code == 403
    assert client.delete("/v1/api-keys/abc", headers=writer).status_code == 403
    assert client.post("/v1/api-keys/abc/rotate", headers=writer).status_code == 403


def test_minted_key_cannot_exceed_its_minters_scopes(client: TestClient, table: Table) -> None:
    """A key is a delegation: an admin without `events:read` cannot grant it."""
    _ = table
    narrow_admin = bearer(TENANT_A, ("org:manage", "events:write"))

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
    client.delete(f"/v1/api-keys/{created['key_id']}", headers=admin)

    events = key_events(table, TENANT_A)

    assert [event["action"] for event in events] == ["waxtrail.api_key.created", "waxtrail.api_key.revoked"]
    assert all(event["target"] == {"type": "api_key", "id": created["key_id"], "label": "ingest"} for event in events)
    assert events[0]["payload"] == {"scopes": ["events:read", "events:write"], "expires_at": None}
    assert events[0]["actor"]["kind"] == "api_key"
    assert created["secret"] not in repr(events)
    assert key_events(table, TENANT_B) == []


def test_rotation_replaces_the_key_and_is_recorded(client: TestClient, table: Table, admin: dict[str, str]) -> None:
    """A rotated key stops working at once, its replacement ingests, and both are audited."""
    old = create(client, admin).json()

    rotated = client.post(f"/v1/api-keys/{old['key_id']}/rotate", headers=admin)

    assert rotated.status_code == 201
    new = rotated.json()
    assert ingest(client, old["secret"]).status_code == 401
    assert ingest(client, new["secret"]).status_code == 200
    actions = [(event["action"], event["target"]["id"]) for event in key_events(table, TENANT_A)]
    assert actions == [("waxtrail.api_key.created", old["key_id"]), ("waxtrail.api_key.rotated", new["key_id"])]
    assert key_events(table, TENANT_A)[1]["payload"]["replaces"] == old["key_id"]


def test_unrecorded_change_is_not_made(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the audit event cannot be stored, no key is minted and none is revoked."""
    live = create(client, admin).json()

    def busy(
        self: EventStore, tenant_id: str, events: Sequence[tuple[int, ValidatedEvent]], *, received_at: datetime
    ) -> dict[int, WriteResult]:
        """Answer `stream_busy` for every event, as a contended stream does.

        Args:
            self: The store, unused.
            tenant_id: The tenant, unused.
            events: The events, by request index.
            received_at: The arrival time, unused.

        Returns:
            `BUSY` for every index.
        """
        _ = (self, tenant_id, received_at)
        return {index: BUSY for index, _event in events}

    monkeypatch.setattr(EventStore, "append_batch", busy)

    minted = create(client, admin)
    revoked = client.delete(f"/v1/api-keys/{live['key_id']}", headers=admin)

    monkeypatch.undo()
    assert minted.status_code == 503
    assert minted.headers["Retry-After"] == "1"
    assert revoked.status_code == 503
    assert len(key_store().list_for_tenant(TENANT_A)) == 2
    assert ingest(client, live["secret"]).status_code == 200


def break_tenant_key(tenant_id: str) -> None:
    """Rewrite a tenant's stored encryption key in the format used before the shared keyring.

    Args:
        tenant_id: The tenant.
    """
    keys = repository(get_settings(), "tenant-keys")
    keys.put({"pk": f"{tenant_id}#KEK", "sk": "0001", "wrapped_kek": b"old", "kms_key_id": "key"})
    reset_keyring_cache()


def shred_tenant_key(tenant_id: str) -> None:
    """Destroy a tenant's encryption key.

    Args:
        tenant_id: The tenant.
    """
    get_keyring().shred(tenant_id)


@pytest.mark.parametrize("loss", [(break_tenant_key, "UnreadableTenantKeyError"), (shred_tenant_key, "OrgShredded")])
def test_a_key_is_revoked_even_when_its_audit_event_cannot_be_sealed(
    client: TestClient,
    admin: dict[str, str],
    loss: tuple[Callable[[str], None], str],
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The key and the key it minted stop working, and each missing event is logged and counted."""
    lose_key, reason = loss
    parent = create(client, admin, ADMIN_SCOPES).json()
    child = create(client, {"Authorization": f"Bearer {parent['secret']}"}).json()
    lose_key(TENANT_A)
    capsys.readouterr()

    revoked = client.delete(f"/v1/api-keys/{parent['key_id']}", headers=admin)

    assert revoked.status_code == 204
    assert ingest(client, parent["secret"]).status_code == 401
    assert ingest(client, child["secret"]).status_code == 401
    for key in (parent, child):
        assert f"Revoking key {key['key_id']} of tenant {TENANT_A}" in caplog.text
        assert key["secret"] not in caplog.text
    metrics = [json.loads(line) for line in capsys.readouterr().out.splitlines() if UNRECORDED_METRIC in line]
    assert [line["Environment"] for line in metrics] == [get_settings().environment] * 2
    assert [line[UNRECORDED_METRIC] for line in metrics] == [1, 1]
    assert {(line["tenant_id"], line["key_id"], line["reason"]) for line in metrics} == {
        (TENANT_A, key["key_id"], reason) for key in (parent, child)
    }


@pytest.mark.parametrize(
    ("lose_key", "error"), [(break_tenant_key, UnreadableTenantKeyError), (shred_tenant_key, OrgShredded)]
)
def test_no_key_is_made_when_its_audit_event_cannot_be_sealed(
    client: TestClient, admin: dict[str, str], lose_key: Callable[[str], None], error: type[Exception]
) -> None:
    """Only a revocation goes ahead unrecorded: create and rotate still fail and store nothing."""
    live = create(client, admin).json()
    lose_key(TENANT_A)

    with pytest.raises(error):
        create(client, admin)
    with pytest.raises(error):
        client.post(f"/v1/api-keys/{live['key_id']}/rotate", headers=admin)

    records = key_store().list_for_tenant(TENANT_A)
    assert len(records) == 2
    assert not any(record.is_revoked or record.is_superseded for record in records)
