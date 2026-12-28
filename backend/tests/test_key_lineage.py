"""Revoking an API key revokes the keys it minted, over moto."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from boto3.dynamodb.conditions import Key
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint

from waxtrail.db import repository
from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID
from waxtrail.domains.events.store import BUSY, EventStore, stream_pk
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

    from waxtrail.domains.events.schema import ValidatedEvent
    from waxtrail.domains.events.store import WriteResult

TENANT = "01M9CSNAB91GRX5N3S30DEDYPZ"
ADMIN_SCOPES = ("org:manage", "events:write", "events:read")


def operator_key() -> str:
    """Mint an admin key by hand, as an operator bootstraps a tenant.

    Returns:
        The plaintext key.
    """
    store = DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))
    return mint(user_id=f"svc-{TENANT}", tenant_id=TENANT, scopes=ADMIN_SCOPES, kind="service", store=store).plaintext


def bearer(plaintext: str) -> dict[str, str]:
    """Present a key.

    Args:
        plaintext: The key.

    Returns:
        The Authorization header.
    """
    return {"Authorization": f"Bearer {plaintext}"}


def create(client: TestClient, minter: str, scopes: Sequence[str] = ADMIN_SCOPES) -> dict[str, Any]:
    """Mint a key through the API.

    Args:
        client: The test client.
        minter: The minting key's plaintext.
        scopes: The new key's scopes.

    Returns:
        The create response's body.
    """
    response = client.post("/v1/api-keys", headers=bearer(minter), json={"name": "key", "scopes": list(scopes)})
    assert response.status_code == 201
    return response.json()


def revoke(client: TestClient, caller: str, key_id: str) -> int:
    """Revoke a key through the API.

    Args:
        client: The test client.
        caller: The revoking key's plaintext.
        key_id: The key to revoke.

    Returns:
        The response's status code.
    """
    return client.delete(f"/v1/api-keys/{key_id}", headers=bearer(caller)).status_code


def works(client: TestClient, plaintext: str) -> bool:
    """Say whether an admin key still authenticates.

    Args:
        client: The test client.
        plaintext: The key.

    Returns:
        True when it can list keys, false when it is refused as unauthenticated.
    """
    status = client.get("/v1/api-keys", headers=bearer(plaintext)).status_code
    assert status in {200, 401}
    return status == 200


@pytest.fixture
def operator(table: Table) -> str:
    """Bootstrap the tenant with one operator-minted admin key.

    Args:
        table: The event table, created with every other table.

    Returns:
        The plaintext key.
    """
    _ = table
    return operator_key()


def test_revoking_a_key_revokes_every_generation_it_minted(client: TestClient, operator: str) -> None:
    """A leaked admin key leaves neither its children nor theirs working, and no other key is touched."""
    leaked = create(client, operator)
    child = create(client, leaked["secret"])
    grandchild = create(client, child["secret"])
    bystander = create(client, operator)

    assert revoke(client, operator, leaked["key_id"]) == 204

    assert not works(client, leaked["secret"])
    assert not works(client, child["secret"])
    assert not works(client, grandchild["secret"])
    assert works(client, bystander["secret"])
    assert works(client, operator)


def test_each_revoked_descendant_is_recorded_in_the_audit_stream(
    client: TestClient, table: Table, operator: str
) -> None:
    """The stream holds one revoke event for the key and one for each key it minted."""
    leaked = create(client, operator)
    create(client, leaked["secret"])
    pk = stream_pk(TENANT, SYSTEM_ORGANIZATION_ID)
    events = Key("PK").eq(pk) & Key("SK").begins_with("E#")
    before = table.query(KeyConditionExpression=events)["Count"]

    revoke(client, operator, leaked["key_id"])

    assert table.query(KeyConditionExpression=events)["Count"] == before + 2


def test_the_caller_survives_revoking_the_key_that_minted_it(client: TestClient, operator: str) -> None:
    """An admin can retire their key's minter without losing their own key or the keys it minted."""
    first = create(client, operator)
    second = create(client, first["secret"])
    minted_by_second = create(client, second["secret"])
    sibling = create(client, first["secret"])

    assert revoke(client, second["secret"], first["key_id"]) == 204

    assert works(client, second["secret"])
    assert works(client, minted_by_second["secret"])
    assert not works(client, sibling["secret"])


def test_revoking_a_rotated_key_in_its_grace_period_spares_its_replacement(client: TestClient, operator: str) -> None:
    """A key that rotated itself is its replacement's minter on record, but the replacement is kept."""
    original = create(client, operator)
    child = create(client, original["secret"])
    rotated = client.post(
        f"/v1/api-keys/{original['key_id']}/rotate",
        headers=bearer(original["secret"]),
        json={"grace_seconds": 600},
    )
    assert rotated.status_code == 201

    assert revoke(client, operator, original["key_id"]) == 204

    assert not works(client, original["secret"])
    assert not works(client, child["secret"])
    assert works(client, rotated.json()["secret"])


def test_an_unrecorded_revocation_changes_nothing_and_can_be_retried(
    client: TestClient, operator: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the stream is too busy to record the first revoke, no key is revoked until a retry succeeds."""
    leaked = create(client, operator)
    child = create(client, leaked["secret"])

    def busy(
        self: EventStore, tenant_id: str, events: Sequence[tuple[int, ValidatedEvent]], **kwargs: object
    ) -> dict[int, WriteResult]:
        """Report the stream as busy.

        Args:
            self: The store.
            tenant_id: The tenant.
            events: The events to append.
            **kwargs: The remaining arguments.

        Returns:
            `BUSY` for every index.
        """
        _ = (self, tenant_id, kwargs)
        return {index: BUSY for index, _event in events}

    with monkeypatch.context() as patched:
        patched.setattr(EventStore, "append_batch", busy)
        assert revoke(client, operator, leaked["key_id"]) == 503
    assert works(client, child["secret"])

    assert revoke(client, operator, leaked["key_id"]) == 204
    assert not works(client, child["secret"])


def test_the_key_list_names_the_key_that_created_or_rotated_each_key(client: TestClient, operator: str) -> None:
    """A key names what minted or rotated it, and the tenant's first key names the operator."""
    admin = create(client, operator)
    worker = create(client, admin["secret"], ["events:write"])
    rotated = client.post(f"/v1/api-keys/{worker['key_id']}/rotate", headers=bearer(operator)).json()

    listed = {
        key["key_id"]: key["created_by"] for key in client.get("/v1/api-keys", headers=bearer(operator)).json()["items"]
    }

    operator_id = admin["created_by"]
    assert listed == {
        operator_id: f"svc-{TENANT}",
        admin["key_id"]: operator_id,
        worker["key_id"]: admin["key_id"],
        rotated["key_id"]: operator_id,
    }
