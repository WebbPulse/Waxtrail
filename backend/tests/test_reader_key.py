"""The browser cases' per-run key, over moto and an in-process API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import pytest
from pydantic import ValidationError
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint
from webbpulse.tenancy.core import new_org_id

from e2e.isolation_tenants import ORGANIZATION_ID, seed_event
from e2e.reader_key import API_KEYS_ROUTE, READER_LABEL, READER_LIFETIME, CreatedKey, create_reader, temporary_reader
from scripts.provision_isolation_tenants import ADMIN_SCOPES
from waxtrail.db import repository
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.e2e.client import E2EClient
    from webbpulse.identity.api_keys import ApiKeyRecord

TENANT_ID = str(new_org_id())
"""The test tenant."""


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


def sign_in(client: TestClient, store: DynamoApiKeyStore, *scopes: str) -> E2EClient:
    """Give the client a new key of the test tenant.

    Args:
        client: The in-process API.
        store: The API key store.
        *scopes: What the key may do.

    Returns:
        The client, as the type the fixture passes.
    """
    minted = mint(
        user_id=f"svc-{TENANT_ID}", tenant_id=TENANT_ID, name="stored", scopes=scopes, kind="service", store=store
    )
    client.headers["Authorization"] = f"Bearer {minted.plaintext}"
    return cast("E2EClient", client)


def readers(store: DynamoApiKeyStore) -> list[ApiKeyRecord]:
    """List the keys created for the browser cases.

    Args:
        store: The API key store.

    Returns:
        Their records.
    """
    return [record for record in store.list_for_tenant(TENANT_ID) if record.name == READER_LABEL]


def test_the_key_reads_the_tenants_events_and_can_do_nothing_else(client: TestClient, store: DynamoApiKeyStore) -> None:
    """Everything the console asks for is answered, and writes and key management are refused."""
    admin = sign_in(client, store, *ADMIN_SCOPES)
    assert client.post("/v1/events", json={"events": [seed_event(TENANT_ID)]}).status_code == 200

    with temporary_reader(admin) as key:
        headers = {"Authorization": f"Bearer {key.get_secret_value()}"}
        query = {"organization_id": ORGANIZATION_ID}
        assert client.get("/v1/me", headers=headers).json()["scopes"] == ["events:read"]
        for path in ("/v1/events", "/v1/events/1", "/v1/facets", "/v1/verify", "/v1/verify-runs"):
            assert client.get(path, params=query, headers=headers).status_code == 200, path
        events = {"events": [seed_event(TENANT_ID)]}
        assert client.post("/v1/events", json=events, headers=headers).status_code == 403
        assert client.get(API_KEYS_ROUTE, headers=headers).status_code == 403

    assert client.get("/v1/me", headers=headers).status_code == 401


def test_the_key_is_hidden_from_the_public_log_before_it_is_used(
    client: TestClient, store: DynamoApiKeyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner is told to mask the key, and nothing else, before a case can use it."""
    masked: list[str] = []
    monkeypatch.setattr("e2e.reader_key.mask_in_runner_log", masked.append)

    with temporary_reader(sign_in(client, store, *ADMIN_SCOPES)) as key:
        assert masked == [key.get_secret_value()]


def test_the_key_expires_within_the_hour_if_it_is_never_revoked(client: TestClient, store: DynamoApiKeyStore) -> None:
    """A run cancelled before its teardown leaves a key that soon stops working."""
    before = datetime.now(UTC)
    with temporary_reader(sign_in(client, store, *ADMIN_SCOPES)):
        (record,) = readers(store)

    assert before < datetime.fromtimestamp(record.expires_at, UTC) <= datetime.now(UTC) + READER_LIFETIME
    assert timedelta(hours=1) >= READER_LIFETIME


def test_the_key_is_revoked_when_the_cases_fail(client: TestClient, store: DynamoApiKeyStore) -> None:
    """An error inside the block still revokes the key, and only that key."""
    admin = sign_in(client, store, *ADMIN_SCOPES)

    with pytest.raises(LookupError), temporary_reader(admin):
        raise LookupError

    assert [record.is_revoked for record in readers(store)] == [True]
    assert [record.name for record in store.list_for_tenant(TENANT_ID) if not record.is_revoked] == ["stored"]


def test_a_refused_creation_says_only_the_status(client: TestClient, store: DynamoApiKeyStore) -> None:
    """A key that may not manage keys creates none, and the failure names no key."""
    with (
        pytest.raises(RuntimeError, match=r"was not created: the API answered 403$"),
        temporary_reader(sign_in(client, store, "events:read")),
    ):
        pytest.fail("No key should have been handed out.")

    assert readers(store) == []


def test_a_refused_revocation_fails_without_the_key(client: TestClient, store: DynamoApiKeyStore) -> None:
    """A revocation the API refuses fails the run, and the failure does not quote the key."""
    admin = sign_in(client, store, *ADMIN_SCOPES)

    with (
        pytest.raises(RuntimeError, match=r"was not revoked and will expire: the API answered 401$") as failure,
        temporary_reader(admin) as key,
    ):
        client.headers["Authorization"] = "Bearer unknown"

    assert key.get_secret_value() not in str(failure.value)


def test_a_key_that_can_do_more_is_revoked_unused(
    client: TestClient, store: DynamoApiKeyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the API answers with other scopes than asked for, the key is never handed out."""
    admin = sign_in(client, store, *ADMIN_SCOPES)

    def create_wider(client: E2EClient) -> CreatedKey:
        """Create the key, answering as if the API had granted every scope.

        Args:
            client: The tenant's client.

        Returns:
            The key with the wider answer.
        """
        return create_reader(client).model_copy(update={"scopes": ADMIN_SCOPES})

    monkeypatch.setattr("e2e.reader_key.create_reader", create_wider)

    with pytest.raises(RuntimeError, match="was not used"), temporary_reader(admin):
        pytest.fail("The key should not have been handed out.")

    assert [record.is_revoked for record in readers(store)] == [True]


def test_an_unreadable_answer_does_not_quote_the_key() -> None:
    """A response missing a field fails without printing the ones it has."""
    with pytest.raises(ValidationError) as failure:
        CreatedKey.model_validate_json('{"secret": "plaintext-key", "scopes": ["events:read"]}')

    assert "plaintext-key" not in str(failure.value)
