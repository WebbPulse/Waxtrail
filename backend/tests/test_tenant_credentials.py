"""Where a test tenant's key comes from: SSM on staging, a fresh mint locally, nowhere in production."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

import pytest
from pydantic import ValidationError
from webbpulse.identity.api_keys import InMemoryApiKeyStore, verify

from e2e.tenant_credentials import local_credential, read_credential, tenant_credential
from waxtrail.settings import reset_settings_cache

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    import boto3

    from e2e.tenant_credentials import SsmReader

STORED_KEY = "stored-admin-key"
"""The made-up key the stand-in answers with."""

PARAMETER = "/test/tenant"
"""The parameter the stand-in holds."""


class OneParameter:
    """An SSM client that holds one encrypted parameter."""

    def __init__(self, value: str) -> None:
        """Hold a value.

        Args:
            value: The parameter's decrypted value.
        """
        self.value = value

    def get_parameter(self, *, Name: str, WithDecryption: bool) -> Mapping[str, Mapping[str, object]]:  # noqa: N803
        """Read the parameter.

        Args:
            Name: The parameter's full name.
            WithDecryption: Whether to decrypt it.

        Returns:
            The response.
        """
        assert (Name, WithDecryption) == (PARAMETER, True)
        return {"Parameter": {"Value": self.value}}


def test_the_stored_key_is_hidden_from_the_public_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner is told to mask the key, and nothing else, before a case is given it."""
    masked: list[str] = []
    monkeypatch.setattr("e2e.tenant_credentials.mask_in_runner_log", masked.append)

    credential = read_credential(
        OneParameter(json.dumps({"tenant_id": "tenant", "api_key": STORED_KEY})),
        PARAMETER,
    )

    assert masked == [STORED_KEY]
    assert credential.api_key.get_secret_value() == STORED_KEY


def test_an_unreadable_parameter_does_not_quote_the_key() -> None:
    """A stored value missing a field fails without printing the ones it has."""
    with pytest.raises(ValidationError) as failure:
        read_credential(OneParameter(json.dumps({"api_key": STORED_KEY})), PARAMETER)

    assert STORED_KEY not in str(failure.value)


class NoSession:
    """A boto3 session that fails the test when a client is asked for."""

    def client(self, service: str) -> SsmReader:
        """Refuse to build a client.

        Args:
            service: The AWS service.

        Raises:
            AssertionError: Always.
        """
        message = f"A local run asked AWS for {service}"
        raise AssertionError(message)


@pytest.fixture
def local_run(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A run against a local stack, with nothing cached before or after it."""
    monkeypatch.setenv("E2E_ENVIRONMENT", "local")
    local_credential.cache_clear()
    reset_settings_cache()
    yield
    local_credential.cache_clear()
    reset_settings_cache()


@pytest.mark.usefixtures("local_run")
def test_a_local_run_mints_masked_tenants_and_asks_aws_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each name is one tenant for the whole run, its key works in the store, and the log hides it."""
    masked: list[str] = []
    store = InMemoryApiKeyStore()
    monkeypatch.setattr("e2e.tenant_credentials.mask_in_runner_log", masked.append)
    monkeypatch.setattr("e2e.tenant_credentials.local_key_store", lambda: store)
    session = cast("boto3.session.Session", NoSession())

    first = tenant_credential("tenant-c", session)
    second = tenant_credential("tenant-d", session)

    assert tenant_credential("tenant-c", session) is first
    assert first.tenant_id != second.tenant_id
    assert masked == [first.api_key.get_secret_value(), second.api_key.get_secret_value()]
    record = verify(first.api_key.get_secret_value(), store=store)
    assert record is not None
    assert record.tenant_id == first.tenant_id


@pytest.mark.usefixtures("local_run")
@pytest.mark.parametrize("endpoint", [None, "https://dynamodb.us-west-2.amazonaws.com"])
def test_a_local_tenant_is_never_minted_into_an_account(monkeypatch: pytest.MonkeyPatch, endpoint: str | None) -> None:
    """Without a DynamoDB on this machine nothing is minted."""
    if endpoint is None:
        monkeypatch.delenv("DYNAMODB_ENDPOINT_URL", raising=False)
    else:
        monkeypatch.setenv("DYNAMODB_ENDPOINT_URL", endpoint)

    with pytest.raises(RuntimeError, match="on this machine"):
        tenant_credential("tenant-c", cast("boto3.session.Session", NoSession()))


def test_production_has_no_test_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    """A production run skips instead of reading or minting a key."""
    monkeypatch.setenv("E2E_ENVIRONMENT", "production")

    with pytest.raises(pytest.skip.Exception):
        tenant_credential("tenant-c", cast("boto3.session.Session", NoSession()))
