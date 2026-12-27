"""Provisioning the staging isolation tenants, over moto and an in-process API."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pytest
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore

from e2e.isolation_tenants import ORGANIZATION_ID
from scripts.provision_isolation_tenants import ADMIN_SCOPES, provision
from waxtrail.db import repository
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    import httpx
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

NAME = "/waxtrail-staging/e2e-isolation/tenant-a"


class MemoryParameters:
    """An in-memory parameter store that can refuse to write."""

    def __init__(self, *, writable: bool = True) -> None:
        """Start empty.

        Args:
            writable: Whether `create` succeeds.
        """
        self.values: dict[str, str] = {}
        self.writable = writable

    def exists(self, name: str) -> bool:
        """Say whether a parameter was created.

        Args:
            name: The parameter's name.

        Returns:
            True when it was.
        """
        return name in self.values

    def create(self, name: str, value: str) -> None:
        """Store a value.

        Args:
            name: The parameter's name.
            value: The value.

        Raises:
            PermissionError: When the store is not writable.
        """
        if not self.writable:
            raise PermissionError(name)
        self.values[name] = value


@pytest.fixture
def store(table: Table) -> DynamoApiKeyStore:
    """The API key store over the mocked tables.

    Args:
        table: The event table, created with every other table.

    Returns:
        The store.
    """
    _ = table
    return DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))


def test_a_provisioned_tenant_can_read_its_own_seed_event(client: TestClient, store: DynamoApiKeyStore) -> None:
    """The stored credential authenticates and finds one event under the suite's organization."""
    parameters = MemoryParameters()

    tenant_id = provision(NAME, parameters, store, cast("httpx.Client", client))

    credential: dict[str, Any] = json.loads(parameters.values[NAME])
    assert credential["tenant_id"] == tenant_id
    response = client.get(
        "/v1/events",
        params={"organization_id": ORGANIZATION_ID},
        headers={"Authorization": f"Bearer {credential['api_key']}"},
    )
    assert response.status_code == 200
    assert len(response.json()["events"]) == 1
    assert set(store.list_for_tenant(credential["tenant_id"])[0].scopes) == set(ADMIN_SCOPES)


def test_each_tenant_seeds_facets_of_its_own(client: TestClient, store: DynamoApiKeyStore) -> None:
    """No two tenants share a seeded action or target type, so one showing up elsewhere is a leak."""
    parameters = MemoryParameters()
    seeded: list[set[str]] = []
    for name in (NAME, f"{NAME}-other"):
        provision(name, parameters, store, cast("httpx.Client", client))
        facets = client.get(
            "/v1/facets",
            params={"organization_id": ORGANIZATION_ID},
            headers={"Authorization": f"Bearer {json.loads(parameters.values[name])['api_key']}"},
        ).json()
        seeded.append({*facets["actions"], *facets["target_types"]})

    assert [len(values) for values in seeded] == [2, 2]
    assert seeded[0].isdisjoint(seeded[1])


def test_an_already_provisioned_tenant_is_left_alone(client: TestClient, store: DynamoApiKeyStore) -> None:
    """A rerun mints nothing and keeps the stored credential."""
    parameters = MemoryParameters()
    provision(NAME, parameters, store, cast("httpx.Client", client))
    before = dict(parameters.values)

    assert provision(NAME, parameters, store, cast("httpx.Client", client)) is None
    assert parameters.values == before


def test_a_failed_run_leaves_no_live_key(
    client: TestClient, store: DynamoApiKeyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the credential cannot be stored, the key minted for it is revoked."""
    revoked: list[str] = []
    original = store.revoke

    def spy(key_hash: str) -> None:
        """Note the revoked key, then revoke it.

        Args:
            key_hash: The key's hash.
        """
        revoked.append(key_hash)
        original(key_hash)

    monkeypatch.setattr(store, "revoke", spy)

    with pytest.raises(PermissionError):
        provision(NAME, MemoryParameters(writable=False), store, cast("httpx.Client", client))

    assert len(revoked) == 1
    record = store.get(revoked[0])
    assert record is None or record.revoked_at is not None
